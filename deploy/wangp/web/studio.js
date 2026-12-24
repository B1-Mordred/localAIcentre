"use strict";
// Serverless Gradio view: no Gradio queue, filesystem endpoint or provider key.
(() => {
  const $ = (selector) => document.querySelector(selector);
  const {aliases, presets} = window.b1WanGP;
  const modeFor = row => Object.keys(aliases).find(key => aliases[key] === row?.model_alias);
  let mode = new URLSearchParams(location.search).get("mode") === "t2v" ? "t2v" : "i2v";
  const root = "/v1/media/jobs";
  const finished = new Set(["completed", "failed", "cancelled", "expired", "recovery_required"]);
  const jobKey = /^job_[a-f0-9]{32}$/;
  let csrf, owner, job, timer, requestId, watching = 0;
  let input, sourceJob, imageUrl, clipUrl, previewUrl, submitted = false;
  const hasInput = () => mode === "i2v" && input && (!job || job.id === sourceJob);
  let preferInput = false;
  const message = (text) => { $("#status").textContent = text; };
  const problem = (text) => { $("#issue").textContent = text; };
  function setBusy(busy) {
    submitted = busy;
    $("#queue").disabled = busy || Boolean(job && !finished.has(job.state));
    $("#queue").setAttribute("aria-busy", String(busy));
    $("#upload").disabled = busy || Boolean(job && !finished.has(job.state));
    for (const button of $("#modes").querySelectorAll("button")) button.disabled = $("#upload").disabled;
  }

  async function request(url, options = {}) {
    const headers = new Headers(options.headers);
    if (options.method && options.method !== "GET") {
      if (!csrf) throw Error("Sign in to B1 Media Studio again before submitting.");
      headers.set("X-B1-CSRF", csrf);
    }
    const response = await fetch(url, {credentials: "same-origin", cache: "no-store",
      redirect: "error", signal: AbortSignal.timeout(30000), ...options, headers});
    if (response.status === 401 || response.status === 403)
      throw Error("Session expired or access denied. Sign in to B1 Media Studio again.");
    if (!response.ok) {
      const detail = await response.json().then(r => r.detail).catch(() => null);
      const hint = typeof detail === "string" ? detail : detail?.message;
      throw Error(hint || "B1 returned HTTP " + response.status + ". Check Recent clips before retrying.");
    }
    return response;
  }

  const preset = () => presets.find((p) => p[1] === $("#size input:checked")?.value) || presets[0];
  const replaceBlob = (previous, blob) => {
    if (previous) URL.revokeObjectURL(previous);
    return blob ? URL.createObjectURL(blob) : "";
  };
  function present(kind, src, title, ratio) {
    const frame = $("#image"), video = $("#clip");
    $("#viewtitle").textContent = title;
    $("#show-input").hidden = !hasInput() || src === imageUrl;
    $("#show-result").hidden = !(clipUrl || previewUrl) || src !== imageUrl;
    $("#show-result").textContent = clipUrl ? "Show video" : "Show preview";
    $("#empty").hidden = Boolean(src);
    frame.hidden = kind !== "image" || !src;
    video.hidden = kind !== "video" || !src;
    video.pause();
    if (kind === "image" && src) {
      frame.src = src;
      frame.alt = title;
    }
    if (!src) frame.removeAttribute("src");
    if (!video.hidden && video.src !== src) video.src = src;
    $("#screen").style.aspectRatio = ratio || "16 / 9";
  }

  function showInput() {
    if (!hasInput()) {
      preferInput = false;
      present("image", "", "Video preview", preset()[2].replace("x", " / "));
      $("#show-result").hidden = true;
      return;
    }
    preferInput = Boolean(clipUrl || previewUrl);
    present("image", imageUrl, "First-frame crop", preset()[2].replace("x", " / "));
    $("#show-input").hidden = true;
  }
  function showResult() {
    preferInput = false;
    if (clipUrl) present("video", clipUrl, "Rendered clip" + clipDetails(), clipRatio());
    else if (previewUrl) present("image", previewUrl, "Rough preview · still rendering", clipRatio());
  }
  function clipDetails() {
    const p = job?.redacted_request?.input?.parameters;
    return presets.some(row => row[2] === p?.resolution && row[3] === p?.frames)
      ? " · " + p.resolution.replace("x", " × ") + " · " + p.frames + " frames" : "";
  }
  function clipRatio() {
    const size = job?.redacted_request?.input?.parameters?.resolution;
    return presets.find(p => p[2] === size)?.[2].replace("x", " / ");
  }
  function clearOutput() {
    clearTimeout(timer);
    ++watching;
    const link = $("#download");
    link.hidden = true;
    link.removeAttribute("href");
    const video = $("#clip");
    video.pause();
    video.removeAttribute("src");
    video.load();
    clipUrl = replaceBlob(clipUrl);
    previewUrl = replaceBlob(previewUrl);
  }
  function setMode(key) {
    mode = key;
    const text = mode === "t2v";
    $("#picture").hidden = text;
    for (const button of $("#modes").querySelectorAll("button"))
      button.setAttribute("aria-pressed", String(button.id === mode));
    $("#empty span").textContent = text ? "A preview appears when rendering starts."
      : "Choose a PNG to see the centered crop.";
    $("#prompt textarea").placeholder = text ? "Describe the scene, subject and camera motion…"
      : "Describe movement, lighting or a camera move…";
  }
  function changeMode(key) {
    if (mode === key || submitted || job && !finished.has(job.state)) return;
    clearOutput();
    job = null; requestId = null;
    $("#retry").hidden = true;
    $("#progress").hidden = true;
    problem("");
    message("Ready to queue");
    setMode(key);
    showInput();
    history.replaceState(null, "", "?mode=" + mode);
  }
  async function fileChanged() {
    if (submitted || job && !finished.has(job.state)) return;
    if (job) {
      clearOutput();
      job = null;
      history.replaceState(null, "", location.pathname);
      $("#retry").hidden = true;
      message("Ready to queue");
    }
    const file = $("#upload").files[0];
    problem(""); input = null; sourceJob = null; requestId = null;
    imageUrl = replaceBlob(imageUrl);
    showInput();
    if (!file) return;
    if (file.type !== "image/png" || file.size > 8388608)
      return problem("Choose a PNG up to 8 MiB.");
    try {
      const header = new DataView(await file.slice(0, 24).arrayBuffer());
      if (header.getUint32(0) !== 0x89504e47 || header.getUint32(4) !== 0x0d0a1a0a ||
          [16,20].some(i => header.getUint32(i) > 4096 || header.getUint32(i) < 32))
        throw Error();
      const bitmap = await createImageBitmap(file);
      bitmap.close();
    } catch { return problem("Use a readable PNG between 32 and 4,096 pixels on each side."); }
    if (file !== $("#upload").files[0] || mode !== "i2v" || job) return;
    input = file; imageUrl = replaceBlob(imageUrl, file); showInput();
  }

  function describe(row) {
    const labels = {waiting_for_gpu:"Waiting for the P40", verifying_vram:"Checking GPU memory",
      wangp_cooling:"Waiting for the P40 to cool to 45°C", wangp_starting:"Starting WanGP",
      wangp_loading:"Loading weights", wangp_loading_model:"Loading weights",
      wangp_encoding_text:"Encoding the prompt", wangp_saving:"Saving MP4", wangp_decoding:"Decoding frames",
      warming:"Preparing the P40", loading:"Checking model files", unloading:"Preparing the P40",
      cancelling:"Cancelling…", completed:"Video ready", cancelled:"Cancelled", queued:"Queued"};
    if (row.stage?.startsWith("wangp_inference")) {
      const match = row.stage.match(/(\d+)_of_4$/);
      return match && Number(match[1]) < 4 ? "Rendering · step " + (Number(match[1])+1) + " of 4" : "Rendering";
    }
    return labels[row.stage] || labels[row.state] || String(row.stage || row.state).replaceAll("_", " ");
  }
  function status(row) {
    const value = Math.max(0, Math.min(100, Number(row.progress) || 0));
    const label = describe(row);
    const historyRow = $("#history-items [data-job='" + row.id + "']");
    if (historyRow) historyRow.textContent = historyLabel(row);
    message(finished.has(row.state) || !value ? label : label + " · " + value + "%");
    $("#progress").hidden = finished.has(row.state);
    const bar = $("#progress .wangp-progress"), track = $('[role="progressbar"]');
    bar.style.setProperty("--progress", value + "%");
    bar.removeAttribute("title");
    bar.classList.remove("indeterminate");
    bar.querySelector(".progress-title").textContent = label;
    track.setAttribute("aria-label", label);
    track.setAttribute("aria-valuenow", value);
    track.title = label;
    bar.querySelectorAll(".progress-label").forEach(el => {el.textContent = value + "%";});
    const seconds = Math.max(0, Math.round((Date.parse(row.completed_at || row.finished_at || "") || Date.now())
      / 1000 - Date.parse(row.started_at || row.created_at) / 1000));
    $("#time").textContent = (finished.has(row.state) || !Number.isFinite(seconds)) ? "" :
      Math.floor(seconds/60) + "m " + seconds%60 + "s";
    $("#cancel").hidden = finished.has(row.state);
    $("#cancel").disabled = row.state === "cancelling";
    $("#retry").hidden = true;
    setBusy(submitted);
  }
  function checkRow(row) {
    if (!jobKey.test(row?.id) || !modeFor(row) || row.runtime !== "lan-p40-wangp" ||
        row.owner_id !== owner) throw Error("This clip is not in your WanGP collection.");
    return row;
  }

  async function loadClip(row, session) {
    const file = row.artifacts?.find(a => a.mime_type === "video/mp4");
    if (!file || file.url !== "/artifacts/wangp/" + row.id + "/0.mp4")
      throw Error("The video is not available. Reopen this clip to check again.");
    const blob = await (await request(file.url)).blob();
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", await blob.arrayBuffer()));
    if (session !== watching) return;
    if (Array.from(digest, x => x.toString(16).padStart(2, "0")).join("") !== file.sha256)
      throw Error("Download failed the checksum check. Reconnect to fetch it again.");
    clipUrl = replaceBlob(clipUrl, blob);
    showResult();
    const link = $("#download");
    link.href = clipUrl; link.hidden = false;
    link.download = "wangp-" + row.id.slice(4,12) + ".mp4";
  }

  async function watch(id, session) {
    if (session !== watching) return;
    try {
      const row = checkRow(await (await request(root + "/" + id)).json());
      if (session !== watching) return;
      job = row;
      status(row);
      if (finished.has(row.state)) {
        if (row.state === "completed") await loadClip(row, session);
        else if (row.state !== "cancelled") problem(row.failure_message || "Generation stopped. Check the job in Media Studio.");
        await recent();
        return;
      }
      if (row.state === "running" && row.stage?.startsWith("wangp_") && !preferInput) {
        // A preview can disappear while output is handed off. Never block job
        // polling or the authenticated final download on this optional frame.
        try {
          const response = await request(root + "/" + id + "/preview", {signal:AbortSignal.timeout(4500)});
          if (response.status === 200 && response.headers.get("Content-Type")?.startsWith("image/jpeg")) {
            const preview = await response.blob();
            if (session !== watching) return;
            if (!preferInput) {
              previewUrl = replaceBlob(previewUrl, preview);
              showResult();
            }
          }
        } catch {
          if (session === watching && !previewUrl) message(describe(row) + " · preview pending");
        }
      }
      if (session === watching) timer = setTimeout(() => watch(id, session), 3000);
    } catch (error) {
      if (session !== watching) return;
      problem(error.message);
      $("#retry").hidden = false;
      message("Status unavailable · the job may still be running");
    }
  }

  function select(row) {
    clearOutput();
    const session = watching;
    problem("");
    const changed = job?.id !== row.id;
    // A prior upload belongs to its submitting job, not to an arbitrary
    // history selection. Drop the native selection too, so selecting the
    // same file again will fire the input change event.
    if (changed && row.id !== sourceJob) {
      $("#upload").value = "";
      input = null; sourceJob = null; requestId = null;
      imageUrl = replaceBlob(imageUrl);
    }
    job = row;
    setMode(modeFor(row));
    // Re-open with the job's qualified geometry and seed. Never copy a
    // redacted prompt, upload handle or another job's source into the editor.
    const values = row.redacted_request?.input?.parameters;
    if (changed && values) {
      const match = presets.find(p => p[2] === values.resolution && p[3] === values.frames);
      const option = match && Array.from($("#size").querySelectorAll("input")).find(e => e.value === match[1]);
      if (option && !option.checked) option.click();
      if (Number.isInteger(values.seed) && values.seed >= 0 && values.seed < 2 ** 31) {
        const seed = $("#seed input");
        seed.value = String(values.seed);
        seed.dispatchEvent(new Event("input", {bubbles:true}));
      }
    }
    status(row);
    showInput();
    history.replaceState(null, "", "?job=" + row.id);
    watch(row.id, session);
  }

  function historyLabel(row) {
    return [modeFor(row).toUpperCase(), new Date(row.created_at).toLocaleString(), row.id.slice(4,12), describe(row)].join("  ·  ");
  }
  async function recent(resume = false) {
    const rows = (await (await request(root + "?runtime=lan-p40-wangp&limit=100")).json())
      .filter(j => modeFor(j) && j.owner_id === owner && jobKey.test(j.id));
    const host = $("#history-items");
    host.replaceChildren();
    if (!rows.length) host.textContent = "Your queued and completed WanGP clips will appear here.";
    for (const row of rows.slice(0, 12)) {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.job = row.id;
      button.textContent = historyLabel(row);
      button.addEventListener("click", () => {if (!submitted) select(checkRow(row));});
      host.append(button);
    }
    if (!resume) return;
    const id = new URLSearchParams(location.search).get("job");
    if (jobKey.test(id)) select(checkRow(await (await request(root + "/" + id)).json()));
    else {
      const pending = rows.find(row => modeFor(row) === mode && !finished.has(row.state));
      if (pending) select(pending);
    }
  }

  async function queue() {
    if (submitted || job && !finished.has(job.state)) return;
    problem("");
    const prompt = $("#prompt textarea").value.trim();
    const seed = $("#seed input").valueAsNumber;
    if (mode === "i2v" && !hasInput()) { $("#upload").focus(); return problem("Choose a PNG for your first frame."); }
    if (!/^[\p{Letter}\p{Number}]/u.test(prompt) || /[{}[\]<>|\\/@#$!;\p{C}\u2028\u2029]/u.test(prompt) ||
        Array.from(prompt).length > 1500) {
      $("#prompt textarea").focus();
      return problem("Write one line of plain text, starting with a letter or number. No links or commands.");
    }
    if (!Number.isInteger(seed) || seed < 0 || seed > 2147483647)
      return problem("Enter a whole-number seed from 0 to 2,147,483,647.");
    const source = mode === "i2v" ? input : null;
    const [, , resolution, frames] = preset();
    const fingerprint = JSON.stringify([mode, prompt, seed, resolution, frames]);
    const op = requestId?.file === source && requestId?.key === fingerprint
      ? requestId : {file: source, key: fingerprint, id: crypto.randomUUID()};
    requestId = op;
    setBusy(true);
    try {
      if (source && !op.ref) {
        message("Uploading first frame…");
        const response = await request("/v1/media/uploads", {method:"POST",
          headers:{"Content-Type":"image/png","X-B1-Field":"source_image","X-B1-Filename":"source.png"},body:source});
        op.ref = (await response.json()).input.id;
      }
      message("Submitting to the B1 queue…");
      const response = await request(root, {method:"POST", headers:{"Content-Type":"application/json",
        "Idempotency-Key":op.id}, body: JSON.stringify({modality:"video",operation:source ? "image-to-video" : "text-to-video",
        priority:"video",model:aliases[mode],input:{...(source ? {source_image:op.ref} : {}),prompt,seed,resolution,frames}})});
      const row = checkRow(await response.json());
      requestId = null;
      sourceJob = source ? row.id : null;
      select(row);
      if (matchMedia("(max-width:760px)").matches) $("#viewer").scrollIntoView({block:"start"});
      await recent();
    } catch (e) {
      problem(e.message);
      if (!job || finished.has(job.state)) message("Check Recent clips before retrying.");
    } finally {setBusy(false);}
  }
  async function cancel() {
    if (!job || finished.has(job.state)) return;
    const id = job.id;
    $("#cancel").disabled = true;
    message("Requesting cancellation…");
    try {
      const row = checkRow(await (await request(root + "/" + id, {method:"DELETE"})).json());
      if (job?.id === id) select(row);
    } catch (e) {problem(e.message); $("#cancel").disabled = false;}
  }
  async function initialize() {
    setBusy(true);
    setMode(mode);
    $("#i2v").onclick = () => changeMode("i2v");
    $("#t2v").onclick = () => changeMode("t2v");
    $("#upload").addEventListener("change", fileChanged);
    $("#size").addEventListener("change", () => {
      if (!job || hasInput() && finished.has(job.state)) showInput();
    });
    $("#show-input").onclick = showInput;
    $("#show-result").onclick = showResult;
    $("#queue").onclick = queue;
    $("#cancel").onclick = cancel;
    $("#retry").onclick = () => job ? select(job) : location.reload();
    $("#refresh").onclick = () => recent().catch(e => problem(e.message));
    $("#random").onclick = () => {
      const field = $("#seed input");
      field.value = crypto.getRandomValues(new Uint32Array(1))[0] >>> 1;
      field.dispatchEvent(new Event("input", {bubbles:true}));
    };
    try {
      const session = await (await request("/auth/status")).json();
      if (!session.authenticated || !session.csrf_token) throw Error("Sign in to B1 Media Studio first.");
      csrf = session.csrf_token;
      owner = session.subject_id;
      message("Ready to queue");
      $("#progress").hidden = true;
      showInput();
      await recent(true);
      setBusy(false);
    } catch (e) {
      message("Could not load your workspace");
      problem(e.message);
      $("#retry").hidden = false;
    }
  }
  const observer = new MutationObserver(start);
  function start() {
    if (!$("#refresh") || !$("#queue") || !$("#progress .progress-title") || !$("#seed input") ||
        !$("#size input:checked") || !$("#prompt textarea")) return;
    observer.disconnect();
    initialize();
  }
  observer.observe(document.documentElement, {subtree:true, childList:true});
  start();
})();
