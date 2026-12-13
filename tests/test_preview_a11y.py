"""Accessible names, contrast variables and the in-use badge of the preview page."""

import html
import re
import urllib.request
from collections import Counter

from test_preview_page import scene  # noqa: F401  (fixture: a study with a desk and a chair)

from agentic_sim_world_gen import service
from agentic_sim_world_gen.preview import page, server


def html_of(d):
    service.refresh(d)
    return (d / page.PAGE).read_text()


def test_contrast_variables_in_css():
    css = page._CSS
    assert "--accent-ink:#4a7400" in css and "--on-accent:#fff" in css
    assert "--accent-ink:#8fd400" in css and "--on-accent:#0c1016" in css
    assert ".step.now { background:var(--accent-ink)" in css and "color:var(--on-accent)" in css
    assert ".step.done { border-color:var(--accent-ink); color:var(--accent-ink)" in css
    assert ".ok { background:var(--accent-bg); color:var(--accent-ink)" in css


def test_controls_and_pending_steps_have_visible_edges():
    """A pending step chip and the controls had only --line (1.2:1 on the page), white on white."""
    css = page._CSS
    assert "--control:#7d8697" in css and "--control:#6b7585" in css  # >= 3:1 on --bg and --panel
    assert ".step { text-decoration:none; border:1px dashed var(--muted)" in css
    for sel in (".card {", ".opt-card {", ".tools button {", "#undo {", ".fb-form input[type=text] {",
                "table.assume button {", ".note-form input {", ".notes button {"):
        rule = css[css.index(sel):].split("}")[0]
        assert "var(--control)" in rule and "var(--line)" not in rule, sel


def test_no_duplicate_button_names(scene):  # noqa: F811
    h = html_of(scene)
    labels = re.findall(r"<button[^>]*aria-label='([^']+)'", h)
    assert labels and not [n for n, c in Counter(labels).items() if c > 1]
    for name in ("複製", "削除"):
        assert f"aria-label='{name}：机'" in h and f"class='{'dup' if name == '複製' else 'del'}' aria-label='{name}：机'" in h
    # every aria-label starts with the visible text of its button
    for m in re.finditer(r"<button[^>]*aria-label='([^']+)'[^>]*>([^<]+)</button>", h):
        assert m.group(1).startswith(m.group(2)), m.group(0)


def test_room_edit_names(scene):  # noqa: F811
    h = html_of(scene)
    assert "aria-label='小物の量'" in h
    for t in ("部屋の寸法", "小物の量", "照明"):
        assert f"aria-label='適用：{t}'" in h


def test_selected_card_says_in_use(scene):  # noqa: F811
    h = html_of(scene)
    cards = re.findall(r"<button type='button' class='card( sel)?' aria-pressed='(true|false)'[^>]*>.*?</button>", h, re.DOTALL)
    assert cards
    assert "<div class='card" not in h
    for sel, pressed, in cards:
        assert (pressed == "true") == bool(sel)
    sel = re.findall(r"<button type='button' class='card sel'[^>]*>.*?</button>", h, re.DOTALL)
    assert sel and all("使用中</span>" in s and "<div" not in s for s in sel)


def test_card_button_css():
    from agentic_sim_world_gen.preview.page import _CSS
    assert ".card:focus-visible" in _CSS and "font:inherit" in _CSS


def test_svg_static_is_img_with_labels(scene):  # noqa: F811
    h = html_of(scene)
    n = len(re.findall(r'<g class="wg-obj', h))
    assert n >= 2
    assert re.search(rf'<svg [^>]*class="wg-plan" role="img" aria-label="配置図（物体 {n} 個）"', h)
    assert "tabindex" not in re.search(r"<svg.*?</svg>", h, re.DOTALL).group(0)  # no dead Tab stops
    for g in re.findall(r'<g class="wg-obj[^>]*>', h):
        assert re.search(r'aria-label="[^"]+、x -?\d+\.\d\d m、y -?\d+\.\d\d m、向き -?\d+°"', g)


def test_svg_editable_is_group_of_buttons(scene):  # noqa: F811
    h = page.editable_svg(html_of(scene))
    assert 'class="wg-plan" role="group"' in h and 'role="img"' not in re.search(r"<svg[^>]*>", h).group(0)
    gs = re.findall(r'<g class="wg-obj[^>]*>', h)
    assert gs
    for g in gs:
        editable = "edit" in re.search(r'class="([^"]*)"', g).group(1).split()
        assert (' tabindex="0"' in g) == editable and (' role="button"' in g) == editable
        assert ("aria-keyshortcuts=" in g) == editable
    assert any(" tabindex" in g for g in gs)


def test_svg_focus_css():
    from agentic_sim_world_gen.preview.page import _CSS
    assert ".wg-obj:focus-visible > polygon" in _CSS


def test_key_moves_are_saved_once_and_turn_by_character():
    from agentic_sim_world_gen.preview.page import _JS
    assert "setTimeout(() => keyEnd(true), 600)" in _JS  # one save 600 ms after the last key
    assert 'e.key === "Enter" && ed.drag && ed.drag.mode === "key"' in _JS
    assert 'e.key === "Escape"' in _JS
    assert '"[{".includes(e.key)' in _JS and '"]}".includes(e.key)' in _JS
    assert "BracketLeft" not in _JS  # e.code is the physical key and differs on a JIS keyboard
    assert "e.shiftKey ? 0.01 : 0.05" in _JS and "e.shiftKey ? 1 : 15" in _JS


def test_skip_link_targets_the_end_of_the_plan(scene):  # noqa: F811
    h = page.editable_svg(html_of(scene))
    assert "<a class='skip' href='#plan-end'>配置図を飛ばす</a>" in h and "id='plan-end'" in h


def test_server_makes_only_the_preview_page_editable(scene, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AGENTIC_SIM_WORLD_GEN_PREVIEW", "127.0.0.1:0")
    html = html_of(scene)
    (scene.parent / "gallery.html").write_text(html)  # the same static svg, but served as the gallery
    url = server.url_for(scene)
    get = lambda u: urllib.request.urlopen(u).read().decode()
    served = get(url)
    assert 'class="wg-plan" role="group"' in served and ' role="button" tabindex="0"' in served
    gallery = get(url.rsplit("/", 2)[0] + "/gallery.html")
    assert 'class="wg-plan" role="img"' in gallery and "tabindex" not in gallery.split("</svg>")[0]


def test_card_and_restore_names_are_unique():
    from agentic_sim_world_gen.preview.page import _history

    h = _history([{"version": v, "t": 1000 * v, "text": "x"} for v in (1, 2, 3)], {}, kept=[1, 2, 3])
    labels = re.findall(r"class='restore'[^>]*aria-label='([^']+)'", h)
    assert len(labels) == 2 and len(set(labels)) == 2 and all(n.startswith("ここに戻す：版 ") for n in labels)


def test_candidate_cards_are_named_by_object(scene):  # noqa: F811
    h = html_of(scene)
    names = re.findall(r"class='card[^']*' aria-pressed='[^']+' aria-label='([^']+)'", h)
    assert names and len(names) == len(set(names))
    assert all(" の候補" in n and re.match(r"\[\d+\] ", n) for n in names)
    assert any(n.endswith("、使用中）") for n in names)
    # aria-describedby targets exist; ids are unique
    ids = re.findall(r"\bid='([^']+)'", h)
    assert len(ids) == len(set(ids))
    for ref in re.findall(r"aria-describedby='([^']+)'", h):
        assert all(i in ids for i in ref.split()), ref
    # every card's aria-label starts with its visible text (ignoring the 使用中 badge)
    for m in re.finditer(r"<button[^>]*class='card[^']*'[^>]*aria-label='([^']+)'[^>]*>(.*?)</button>", h):
        vis = re.sub(r"<span class='badge ok'>使用中</span>", "", m.group(2))
        first = re.search(r"<span class='name'>([^<]*)", vis).group(1).strip()
        assert m.group(1).startswith(html.unescape(first)), (m.group(1), first)


def test_restore_button_asks_first():
    from agentic_sim_world_gen.preview.page import _JS
    assert "askRestore(t)" in _JS and "restore-confirm" in _JS
    assert "このバージョンに戻しますか" in _JS and "restore-cancel" in _JS
    i = _JS.index("const askRestore")
    assert _JS.count('act({op: "restore", version') == 1 and _JS.index('act({op: "restore", version') > i
    assert 'k.key === "Escape"' in _JS[i:i + 1500] and ".restore-go\").focus()" in _JS[i:i + 1500]


def test_restore_click_does_not_call_act_directly():
    from agentic_sim_world_gen.preview.page import _JS
    i = _JS.index('t.classList.contains("restore")')
    assert "act(" not in _JS[i:i + 120] and "askRestore(t)" in _JS[i:i + 120]
    assert 'if (t.id === "undo") return act({op: "restore"}, "取り消しています…"' in _JS
    assert 'box.remove();\n    if (!ed.pending) act({op: "restore", version: +t.dataset.version}' in _JS
    assert 'document.querySelector(".restore-confirm")' in _JS and "t.focus()" in _JS
