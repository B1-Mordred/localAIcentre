"""Compile the pinned WanGP Gradio UI as a read-only B1 client. No model or server."""
import json
from pathlib import Path
import re
import shutil
import sys
import gradio as gr
from gradio.routes import App
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
sys.path[:0] = ["/opt/WanGP", str(HERE.parent)]
from shared.gradio import ui_studio
from shared.gradio.progress import WangpProgress
from wangp_profile import PRESETS, ALIASES, ENGINE

assert gr.__version__ == "5.29.0"
out = Path(sys.argv[1])
frontend = Path(gr.__file__).parent / "templates" / "frontend"
theme = ui_studio.create_theme("default")
progress = WangpProgress()
progress((0, 100), desc="Ready")
with ui_studio.Blocks(title="WanGP · B1 Media Studio", theme=theme, analytics_enabled=False,
                      css=WangpProgress.css()) as ui:
    gr.HTML("""<header id="mast"><div><a href="/">B1 Media Studio</a><span aria-hidden="true"> / </span>
        <strong>WanGP</strong></div><a href="#history">Recent clips</a></header>
        <h1>Create a video</h1>
        <p class="description">Wan 2.2 A14B · Q5_K_M · LightX2V 4-step · Tesla P40</p>""")
    with gr.Row(elem_id="canvas"):
        with gr.Column(scale=4, min_width=280, elem_id="editor"):
            gr.HTML("""<div id="modes" role="group" aria-label="Starting point">
                  <button type="button" aria-pressed="true" id="i2v">Image to video</button>
                  <button type="button" aria-pressed="false" id="t2v">Text to video</button></div>
                <label id="picture" for="upload"><span>First frame</span>
                <span class="hint">PNG · up to 8 MiB</span>
                <input id="upload" type="file" accept="image/png">
                </label>""")
            gr.Textbox(label="Scene and motion", placeholder="Describe movement, lighting or a camera move…",
                       lines=3, max_lines=6, max_length=1500, elem_id="prompt", interactive=True)
            gr.Radio([title for _, title, _, _ in PRESETS], value=PRESETS[0][1], label="Clip size",
                     interactive=True, elem_id="size")
            with gr.Row():
                gr.Number(value=245, precision=0, minimum=0, maximum=2147483647, label="Seed", elem_id="seed",
                          interactive=True, scale=2, min_width=140)
                gr.Button("New seed", elem_id="random", min_width=110)
            gr.HTML('<div id="issue" role="alert"></div>')
            gr.Button("Queue video", variant="primary", elem_id="queue")
            gr.HTML('<p class="hint">Silent MP4 · 16 fps. Closing this page will not cancel a queued job.</p>')
        with gr.Column(scale=6, min_width=280, elem_id="viewer"):
            gr.HTML("""<div id="viewheading"><h2 id="viewtitle">First-frame crop</h2>
                  <button type="button" class="link" id="show-input" hidden>Show input</button>
                  <button type="button" class="link" id="show-result" hidden>Show video</button></div>
                <div id="screen"><div id="empty"><b>Preview</b>
                <span>Choose a PNG to see the centered crop.</span></div>
                <img id="image" alt="Centered first frame" hidden>
                <video id="clip" controls playsinline preload="metadata" hidden></video></div>
                <div id="summary"><span id="status" role="status">Connecting to B1…</span>
                <span id="time"></span></div>""")
            gr.HTML(progress.render(), elem_id="progress")
            gr.HTML("""<div id="actions"><button id="cancel" class="secondary" hidden>Cancel job</button>
                <a id="download" class="secondary" hidden>Download MP4</a>
                <button id="retry" class="secondary" hidden>Reconnect</button></div>""")
    gr.HTML("""<section id="history"><div id="bar"><h2>Recent clips</h2>
          <button type="button" class="link" id="refresh">Refresh</button></div>
          <div id="history-items"></div></section>
          <footer id="credits">Powered by WanGP · DeepBeepMeep · WanGP Community License 2.0 · Private B1 use</footer>""")

with TestClient(App.create_app(ui)) as client:
    config = client.get("/config").raise_for_status().json()
    index = client.get("/").raise_for_status().text
    css = client.get("/theme.css").raise_for_status().text
assert not config["dependencies"]
config.update(stylesheets=[], enable_queue=False, connect_heartbeat=False, show_api=False, root="",
              app_id=5722024, analytics_enabled=False)
script, = re.findall(r'src="\./(assets/index-[\w-]+\.js)"',index)
style, = re.findall(r'href="\./(assets/index-[\w-]+\.css)"',index)
(out / "index.html").write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>WanGP · B1 Media Studio</title>
<link rel="icon" href="data:,"><link rel="stylesheet" href="./{style}">
<link rel="stylesheet" href="./assets/studio.css">
<script src="./config.js"></script><script type="module" src="./{script}"></script>
<script defer src="./studio.js"></script></head>
<body><gradio-app embed="false" eager="true" control_page_title="true"></gradio-app>
<noscript>WanGP needs JavaScript. <a href="/">Return to B1 Media Studio</a></noscript></body></html>""")
client_data = dict(aliases=ALIASES, presets=PRESETS, engine=ENGINE)
(out / "config.js").write_text("window.gradio_config = "+json.dumps(config)+";\n"
    "window.gradio_config.root = location.origin + location.pathname.replace(/\\/$/,'');\n"
    "window.gradio_api_info = {named_endpoints:{},unnamed_endpoints:{}};\n"
    "window.b1WanGP = "+json.dumps(client_data)+";\n")
(out / "theme.css").write_text(css)
shutil.copyfile(HERE / "studio.js", out / "studio.js")
# Only the hashed module set for these static components. No dev, editor,
# recording, external model picker, WASM or generic Gradio API endpoints.
assets = (HERE / "gradio-5.29.assets").read_text().splitlines()
for name in assets:
    if not re.fullmatch(r"(?:svelte/)?[.\w-]+\.(?:css|js)", name):
        raise ValueError(name)
    dest = out / "assets" / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(frontend / "assets" / name, dest)
# This standalone private app never reports readiness to a Spaces parent.
boot = out / "assets" / "Index-Cuq53rtW.js"
source = boot.read_text()
beacon = "window.parent.postMessage(b,Te),"
if source.count(beacon) != 1:
    raise ValueError("Unexpected Gradio bootstrap; re-audit pinned assets")
boot.write_text(source.replace(beacon, ""))
shutil.copyfile(HERE / "studio.css", out / "assets" / "studio.css")
shutil.copyfile("/opt/WanGP/LICENSE.txt", out / "LICENSE.txt")
print("Built",list(ALIASES.values()),"with",len(config["components"]),"components, no Gradio endpoints")
