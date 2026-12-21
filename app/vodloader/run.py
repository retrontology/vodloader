import argparse
import os
import logging, logging.handlers
import asyncio
import signal
import sys
from hypercorn.config import Config as HypercornConfig
from hypercorn.asyncio import serve
from vodloader.models import TwitchChannel, VideoFile, initialize_models
from vodloader.api import create_api
from vodloader.twitch import twitch, webhook
from vodloader.vodloader import subscribe, cancel_all_downloads
from vodloader.post.transcoding import transcode_listener, transcode_queue, queue_trancodes, cancel_transcoding
from vodloader import config
from vodloader.chat import bot
from vodloader.youtube.auth import client_from_config
from vodloader.youtube.uploader import Uploader


def parse_args():

    parser = argparse.ArgumentParser(
        prog='vodloader',
        description='Automate uploading Twitch streams to YouTube'
    )
    parser.add_argument(
        '-d', '--debug',
        default=logging.INFO,
        const=logging.DEBUG,
        action='store_const'
    )
    return parser.parse_args()


def setup_logger(level=logging.INFO, path='logs'):

    path = os.path.abspath(path)
    if not os.path.exists(path):
        os.mkdir(path)
    logger = logging.getLogger()
    logger.setLevel(level)
    file_handler = logging.handlers.TimedRotatingFileHandler(
        os.path.join(path, 'vodloader.log'),
        when='midnight'
    )
    stream_handler = logging.StreamHandler()
    format = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s')
    file_handler.setFormatter(format)
    stream_handler.setFormatter(format)
    file_handler.setLevel(level)
    stream_handler.setLevel(level)
    logger.handlers.append(file_handler)
    logger.handlers.append(stream_handler)
    
    return logging.getLogger('vodloader')


async def start_chat_bot(logger):
    """Start chat bot as an async task"""
    try:
        await bot.start()
    except Exception as e:
        logger.error(f"Failed to start chat bot: {e}")
        return None


async def main():
    # Initialize args
    args = parse_args()
    logger = setup_logger(args.debug)

    # Create shutdown event
    shutdown_event = asyncio.Event()
    
    # Signal handler for graceful shutdown
    def signal_handler(signum, frame):
        logger.info(f"Received signal {signum}, initiating graceful shutdown...")
        shutdown_event.set()
    
    # Register signal handlers for both SIGINT (Ctrl+C) and SIGTERM (systemd)
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    # Store tasks for cleanup
    api_task = None
    transcode_task = None
    chatbot_task = None
    upload_task = None
    
    try:
        # Initialize DB
        await initialize_models()

        # Initialize Twitch Connections
        await twitch.authenticate_app([])
        webhook.start()
        await webhook.unsubscribe_all()

        # Start chat bot as async task
        chatbot_task = asyncio.create_task(start_chat_bot(logger))
        
        # Give chat bot time to connect
        await asyncio.sleep(2)

        # Subscribe to all active channel webhooks
        channels = await TwitchChannel.get_many(active=True)
        tasks = []
        
        for channel in channels:
            # Join channel with bot and subscribe to webhooks
            tasks.append(bot.join_channel(channel))
            tasks.append(subscribe(channel))
        
        # Subscribe to all channels concurrently
        if tasks:
            await asyncio.gather(*tasks)

        # Setup API
        hypercorn_config = HypercornConfig()
        hypercorn_config.bind = [f"{config.API_HOST}:{config.API_PORT}"]
        hypercorn_config.graceful_timeout = 5  # Allow 5 seconds for graceful shutdown
        api = create_api()

        # Create all async tasks
        api_task = asyncio.create_task(serve(api, hypercorn_config))
        transcode_task = asyncio.create_task(transcode_listener())

        # Upload finished videos to YouTube, if it has been set up
        youtube_client = client_from_config()
        if youtube_client:
            upload_task = asyncio.create_task(Uploader(youtube_client).run())
        else:
            logger.info("YouTube upload is not set up (YOUTUBE_CLIENT_ID etc. missing); uploads are off")

        # Queue existing videos for transcoding
        await queue_trancodes()
        
        logger.info("All services started successfully. Press Ctrl+C to stop.")
        
        # Wait for shutdown signal or task completion
        done, pending = await asyncio.wait(
            [
                asyncio.create_task(shutdown_event.wait()),
                api_task,
                transcode_task,
                chatbot_task
            ],
            return_when=asyncio.FIRST_COMPLETED
        )
        
        # Check if any tasks completed with exceptions
        for task in done:
            if not task.cancelled() and task.exception():
                logger.error(f"Task failed with exception: {task.exception()}")
                
    except Exception as e:
        logger.error(f"Unexpected error in main: {e}")
    finally:
        await cleanup_services(logger, api_task, transcode_task, chatbot_task, upload_task)


async def cleanup_services(logger, api_task, transcode_task, chatbot_task, upload_task=None):
    """Cleanup all services gracefully"""
    logger.info('Shutting down services...')
    
    # Cancel all active downloads first
    logger.info("Cancelling active stream downloads...")
    try:
        await cancel_all_downloads()
    except Exception as e:
        logger.error(f"Error cancelling downloads: {e}")
    
    # Cancel transcoding operations
    logger.info("Cancelling transcoding operations...")
    try:
        await cancel_transcoding()
    except Exception as e:
        logger.error(f"Error cancelling transcoding: {e}")
    
    # Stop chat bot to prevent reconnection attempts
    logger.info("Stopping chat bot...")
    try:
        await bot.stop()
    except Exception as e:
        logger.error(f"Error stopping chat bot: {e}")
    
    # Cancel tasks gracefully with timeout
    # An upload cancelled here is continued from where it stopped at the next start.
    tasks_to_cancel = [
        task for task in [api_task, transcode_task, chatbot_task, upload_task] if task and not task.done()]
    
    if tasks_to_cancel:
        logger.info(f"Cancelling {len(tasks_to_cancel)} running tasks...")
        for task in tasks_to_cancel:
            task.cancel()
        
        # Wait for tasks to complete cancellation with timeout
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks_to_cancel, return_exceptions=True),
                timeout=15.0  # Increased timeout to allow for cleanup
            )
        except asyncio.TimeoutError:
            logger.warning("Some tasks did not complete cancellation within timeout")
    
    # Cleanup webhooks
    logger.info("Unsubscribing from webhooks...")
    try:
        await webhook.unsubscribe_all()
    except Exception as e:
        logger.error(f"Error unsubscribing from webhooks: {e}")
    
    # Stop webhook server
    logger.info("Stopping webhook server...")
    try:
        await webhook.stop()
    except Exception as e:
        logger.error(f"Error stopping webhook server: {e}")
    
    # Close Twitch connection
    logger.info("Closing Twitch connection...")
    try:
        await twitch.close()
    except Exception as e:
        logger.error(f"Error closing Twitch connection: {e}")
    
    logger.info("Shutdown complete")



if __name__ == '__main__':
    try:
        asyncio.run(main())
    except Exception as e:
        print(f"Fatal error: {e}")
        sys.exit(1)
