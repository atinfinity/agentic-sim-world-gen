import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("build_site", Path(__file__).parents[1] / "scripts" / "build_site.py")
build_site = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_site)


def test_alerts_become_admonitions():
    out = build_site.convert("> [!WARNING]\n> line one\n> line two\n\ntext\n", ja=True)
    assert out.startswith('!!! warning "警告"\n\n    line one\n    line two\n\ntext')


def test_links_stay_in_the_site_or_go_to_github():
    text = (
        "English | [日本語](README.ja.md) | [Project page](https://x/)\n"
        "[a](docs/use-ssh.md#2-x) [b](LICENSE) [c](examples/photos) [d](README.ja.md) [e](https://y/) [f](docs/images/w.gif)"
        " [g](docs/en/use-ssh.md#2-install)\n"
    )
    en = build_site.convert(text, ja=False)
    assert "Project page" not in en
    assert "[a](ja/use-ssh/#2-x)" in en and "[f](images/w.gif)" in en and "[d](ja/)" in en
    assert "[g](use-ssh.md#2-install)" in en
    assert "[b](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/LICENSE)" in en
    assert "[c](https://github.com/atinfinity/agentic-sim-world-gen/tree/main/examples/photos)" in en
    assert "[e](https://y/)" in en
    ja = build_site.convert(text, ja=True)
    assert "[a](use-ssh.md#2-x)" in ja and "[f](images/w.gif)" in ja and "[d](index.md)" in ja
    assert "[g](../use-ssh/#2-install)" in ja


def test_readmes_convert():
    root = Path(__file__).parents[1]
    for name, ja in (("README.md", False), ("README.ja.md", True)):
        out = build_site.convert((root / name).read_text(encoding="utf-8"), ja=ja)
        assert "> [!" not in out and "](docs/" not in out  # alerts converted; [![image](...)](...) is fine


def _videos_dir(tmp_path, *names):
    d = tmp_path / "videos"
    d.mkdir()
    for n in names:
        (d / f"{n}.mp4").write_bytes(b"x")
    return d


def test_gif_becomes_looping_video(tmp_path):
    d = _videos_dir(tmp_path, "check_orbit")
    replaced = set()
    for prefix in ("", "../", "docs/"):
        out = build_site.videos(f"a ![orbit \"x\"]({prefix}images/check_orbit.gif) b", replaced, d)
        assert out == (
            f'a <video src="{prefix}videos/check_orbit.mp4" autoplay muted loop playsinline aria-label="orbit &quot;x&quot;"></video> b'
        )
    assert replaced == {"check_orbit"}


def test_linked_gif_becomes_video_with_poster(tmp_path):
    d = _videos_dir(tmp_path, "warehouse_demo")
    replaced = set()
    text = "[![Building](docs/images/warehouse_demo.gif)](docs/videos/warehouse_demo.mp4)"
    out = build_site.videos(text, replaced, d)
    assert out == (
        '<video src="docs/videos/warehouse_demo.mp4" controls muted playsinline preload="none" '
        'poster="docs/images/warehouse_demo_poster.jpg" aria-label="Building"></video>'
    )
    assert replaced == {"warehouse_demo"}
    # as seen from the README after convert(): links already point inside the site
    assert 'src="videos/warehouse_demo.mp4"' in build_site.videos(build_site.convert(text, ja=False), None, d)


def test_gif_stays_without_mp4(tmp_path):
    d = _videos_dir(tmp_path)
    text = "![a](../images/check_orbit.gif) [![b](docs/images/w.gif)](docs/videos/w.mp4)"
    replaced = set()
    assert build_site.videos(text, replaced, d) == text
    assert replaced == set()


def test_ogp_inserted_once(tmp_path):
    (tmp_path / "ja" / "use-ssh").mkdir(parents=True)
    html_ = "<html><head><title>T &amp; U</title></head><body></body></html>"
    pages = {"index.html": "", "ja/use-ssh/index.html": "ja/use-ssh/"}
    for rel in pages:
        (tmp_path / rel).write_text(html_, encoding="utf-8")
    build_site.add_ogp(tmp_path)
    build_site.add_ogp(tmp_path)
    base = "https://atinfinity.github.io/agentic-sim-world-gen/"
    en = (tmp_path / "index.html").read_text(encoding="utf-8")
    ja = (tmp_path / "ja/use-ssh/index.html").read_text(encoding="utf-8")
    for text, rel in ((en, ""), (ja, "ja/use-ssh/")):
        assert text.count('property="og:title"') == 1 and text.count("twitter:card") == 1
        assert f'<meta property="og:url" content="{base}{rel}">' in text
        assert f'<meta property="og:image" content="{base}images/og_card.jpg">' in text
        assert 'content="T &amp; U"' in text and 'content="summary_large_image"' in text
        assert 'og:image:width" content="1200"' in text and 'og:image:height" content="630"' in text
        assert text.index("og:title") < text.index("</head>")
    assert "An agent builds Isaac Sim worlds" in en and "日本語の指示" in ja
