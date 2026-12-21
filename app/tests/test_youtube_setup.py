from vodloader import config as app_config
from vodloader.youtube.auth import OAuthClient, client_from_config


def test_the_oauth_client_comes_from_the_environment_settings(monkeypatch):
    monkeypatch.setattr(app_config, 'YOUTUBE_CLIENT_ID', 'id', raising=False)
    monkeypatch.setattr(app_config, 'YOUTUBE_CLIENT_SECRET', 'secret', raising=False)
    monkeypatch.setattr(app_config, 'YOUTUBE_REDIRECT_URI', 'https://example.test/cb', raising=False)
    assert client_from_config() == OAuthClient('id', 'secret', 'https://example.test/cb')


def test_youtube_counts_as_not_set_up_when_any_setting_is_missing(monkeypatch):
    monkeypatch.setattr(app_config, 'YOUTUBE_CLIENT_ID', 'id', raising=False)
    monkeypatch.setattr(app_config, 'YOUTUBE_CLIENT_SECRET', None, raising=False)
    monkeypatch.setattr(app_config, 'YOUTUBE_REDIRECT_URI', 'https://example.test/cb', raising=False)
    assert client_from_config() is None
