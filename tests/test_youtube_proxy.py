# -*- coding: utf-8 -*-
import urllib.request

from core import youtube_proxy


def test_pac_routes_only_youtube() -> None:
    pac = youtube_proxy.build_pac(40000)
    assert "SOCKS5 127.0.0.1:40000" in pac
    assert '"DIRECT"' in pac
    for domain in ("youtube.com", "googlevideo.com", "ytimg.com", "youtu.be"):
        assert f'"{domain}"' in pac
    assert "FindProxyForURL" in pac


def test_policy_value_is_json_pac() -> None:
    import json

    value = youtube_proxy.policy_value("http://127.0.0.1:5555/proxy.pac")
    data = json.loads(value)
    assert data == {
        "ProxyMode": "pac_script",
        "ProxyPacUrl": "http://127.0.0.1:5555/proxy.pac",
    }
    assert youtube_proxy._is_our_policy(value)
    assert not youtube_proxy._is_our_policy('{"ProxyMode":"direct"}')


def test_pac_server_serves_pac() -> None:
    server = youtube_proxy.PacServer(youtube_proxy.build_pac(40001))
    try:
        url = server.start()
        with urllib.request.urlopen(url, timeout=5) as response:
            body = response.read().decode("utf-8")
            assert response.status == 200
            assert "application/x-ns-proxy-autoconfig" in response.headers.get(
                "Content-Type", ""
            )
        assert "SOCKS5 127.0.0.1:40001" in body
    finally:
        server.stop()


def test_status_keys() -> None:
    data = youtube_proxy.status()
    for key in ("available", "enabled", "port", "proxy_ok", "pac_url", "message"):
        assert key in data
    assert isinstance(data["enabled"], bool)


def test_usque_is_bundled() -> None:
    path = youtube_proxy.find_usque()
    assert path is not None
    assert path.name.lower() == "usque.exe"
    assert path.is_file()
