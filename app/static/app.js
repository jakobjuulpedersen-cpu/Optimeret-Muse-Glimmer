(() => {
  const $ = (id) => document.getElementById(id);

  // A family of damped responses, drawn once and reused on new conversations.
  for (let i = 0; i < 19; i++) {
    const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
    const points = [];
    for (let x = 0; x <= 710; x += 2) {
      const t = (x - 340) / 110;
      const y = 58 + 53 * Math.exp(-t*t*.51) * Math.sin(t * (3.3 + i*.035) + i*.14);
      points.push(x + "," + y.toFixed(2));
    }
    line.setAttribute("d", "M" + points.join(" L"));
    line.setAttribute("opacity", .28 + i*.035);
    $("traces").append(line);
  }
  const emptyView = $("emptyState").cloneNode(true);
  function showWelcome(box) {
    box.replaceChildren(emptyView.cloneNode(true));
    bindEmptyChips();
  }

  const state = {
    chats: [],
    archivedView: false,
    search: "",
    activeChatId: null,
    activeChat: null,
    streaming: false,
    activeTurnId: null,
    turnStartedAt: 0,
    phaseStartedAt: 0,
    phaseText: "",
    phaseName: "",
    stopwatchTimer: null,
    reloading: false,
    profile: "code",
    serverState: "offline",
    physicalCtx: 16384,
    pendingCtx: 16384,
    activeMaxCtx: 16384,
    safeCtxOptions: { code: [4096, 8192, 16384, 32768], free: [4096, 8192, 16384, 32768], base: [4096, 8192, 16384, 32768, 65536] },
    ctxRamEst: {},
    ctxFreeEst: {},
    lastFilePath: null,
    lastFileContent: "",
    sandboxInfo: null,
    defaultWorkdir: "",
  };

  function fmtNum(n) { return Number(n || 0).toLocaleString("da-DK"); }
  function fmtK(n) { return `${Math.round(Number(n) / 1024)}K`; }
  function fmtSec(s) { return `${Number(s || 0).toFixed(1).replace(".", ",")} s`; }
  function fmtClock(ms) {
    const tot = Math.max(0, Math.floor(ms / 1000));
    const m = Math.floor(tot / 60), s = tot % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  }
  function fmtBytes(b) {
    const n = Number(b || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1048576) return `${(n / 1024).toFixed(1).replace(".", ",")} KiB`;
    return `${(n / 1048576).toFixed(2).replace(".", ",")} MiB`;
  }
  function fmtExpiry(sb) {
    if (!sb) return "—";
    if (sb.ttl_key === "session" || !sb.ttl_seconds) return "Kun denne session";
    if (!sb.expires_at) return "Aktiv";
    const rem = sb.expires_at - Date.now() / 1000;
    if (rem <= 0) return "Udløber nu";
    if (rem < 3600) return `Udløber om ${Math.max(1, Math.ceil(rem / 60))} min`;
    if (rem < 86400) return `Udløber om ${Math.ceil(rem / 3600)} t`;
    return `Udløber om ${Math.ceil(rem / 86400)} dage`;
  }

  function toast(msg, ms = 2800) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), ms);
  }

  function escHtml(s) {
    return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function highlightCode(raw, lang = "") {
    const l = (lang || "").toLowerCase();
    const esc = escHtml(raw);
    if (l === "diff") {
      return esc.split("\n").map((line) => {
        if (line.startsWith("+") && !line.startsWith("+++")) return `<span class="diff-add">${line}</span>`;
        if (line.startsWith("-") && !line.startsWith("---")) return `<span class="diff-del">${line}</span>`;
        return line;
      }).join("\n");
    }
    if (l === "m" || l === "matlab" || l === "octave") {
      const mRe = /((?:%[^\n]*)|(?:'(?:''|[^'])*'|"[^"]*")|\b(?:function|end|if|elseif|else|for|while|switch|case|otherwise|try|catch|return|break|continue|global|persistent|struct|cell|zeros|ones|eye|linspace|logspace|load|save|plot|figure|subplot|xlabel|ylabel|title|legend|grid|fprintf|sprintf|disp|size|length|numel|reshape|fft|ifft|mean|std|sum|max|min|true|false)\b|\b\d+(?:\.\d+)?\b)/g;
      return esc.replace(mRe, (m) => {
        if (m.startsWith("%")) return `<span class="syn-com">${m}</span>`;
        if (m.startsWith("'") || m.startsWith('"')) return `<span class="syn-str">${m}</span>`;
        if (/^\d/.test(m)) return `<span class="syn-num">${m}</span>`;
        return `<span class="syn-kw">${m}</span>`;
      });
    }
    const tokenRe = /((?:\/\/[^\n]*|#[^\n]*|\/\*[\s\S]*?\*\/)|(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\b(?:def|class|return|import|from|as|if|elif|else|for|while|try|except|finally|with|async|await|lambda|yield|pass|break|continue|True|False|None|const|let|var|function|auto|int|double|float|bool|void|char|std|template|typename|public|private|struct|namespace|using|constexpr|explicit|static|override|virtual|include|export|bash|echo|exit|then|fi|do|done|esac)\b|\b\d+(?:\.\d+)?\b)/g;
    return esc.replace(tokenRe, (m) => {
      if (m.startsWith("//") || m.startsWith("/*") || (m.startsWith("#") && !/^#include\b/.test(m))) return `<span class="syn-com">${m}</span>`;
      if (m.startsWith('"') || m.startsWith("'")) return `<span class="syn-str">${m}</span>`;
      if (/^\d/.test(m)) return `<span class="syn-num">${m}</span>`;
      return `<span class="syn-kw">${m}</span>`;
    });
  }

  function renderMarkdown(md) {
    const text = String(md || "");
    const parts = [];
    const fenceRe = /```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g;
    let last = 0, m;
    while ((m = fenceRe.exec(text)) !== null) {
      if (m.index > last) parts.push({ type: "text", val: text.slice(last, m.index) });
      parts.push({ type: "code", lang: m[1] || "", val: m[2] });
      last = fenceRe.lastIndex;
    }
    if (last < text.length) parts.push({ type: "text", val: text.slice(last) });
    return parts.map((p) => {
      if (p.type === "code") {
        const encoded = btoa(unescape(encodeURIComponent(p.val)));
        return `<div class="code-block"><div class="code-header"><span>${escHtml(p.lang || "text")}</span><button class="pill-btn sm copy-code-btn" data-b64="${encoded}">Kopiér</button></div><pre><code>${highlightCode(p.val, p.lang)}</code></pre></div>`;
      }
      if (window.MuseMath) {
        const { text: safeTxt, slots } = window.MuseMath.extractMath(p.val);
        return window.MuseMath.restoreMath(renderTextBlocks(safeTxt), slots);
      }
      return renderTextBlocks(p.val);
    }).join("");
  }

  function renderInline(s) {
    let out = escHtml(s).replace(/\\\$/g, "$");
    out = out.replace(/`([^`]+)`/g, '<code class="inline">$1</code>');
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    return out;
  }

  function renderTextBlocks(raw) {
    const lines = raw.split("\n"), html = [];
    let inUl = false, inOl = false;
    const closeLists = () => {
      if (inUl) { html.push("</ul>"); inUl = false; }
      if (inOl) { html.push("</ol>"); inOl = false; }
    };
    for (const line of lines) {
      if (/^###\s+/.test(line)) { closeLists(); html.push(`<h3>${renderInline(line.slice(4))}</h3>`); continue; }
      if (/^##\s+/.test(line)) { closeLists(); html.push(`<h2>${renderInline(line.slice(3))}</h2>`); continue; }
      if (/^#\s+/.test(line)) { closeLists(); html.push(`<h1>${renderInline(line.slice(2))}</h1>`); continue; }
      if (/^>\s?/.test(line)) { closeLists(); html.push(`<blockquote>${renderInline(line.replace(/^>\s?/, ""))}</blockquote>`); continue; }
      if (/^\s*[-*]\s+/.test(line)) {
        if (inOl) { html.push("</ol>"); inOl = false; }
        if (!inUl) { html.push("<ul>"); inUl = true; }
        html.push(`<li>${renderInline(line.replace(/^\s*[-*]\s+/, ""))}</li>`);
        continue;
      }
      if (/^\s*\d+\.\s+/.test(line)) {
        if (inUl) { html.push("</ul>"); inUl = false; }
        if (!inOl) { html.push("<ol>"); inOl = true; }
        html.push(`<li>${renderInline(line.replace(/^\s*\d+\.\s+/, ""))}</li>`);
        continue;
      }
      if (line.trim() === "") { closeLists(); continue; }
      closeLists();
      html.push(`<p>${renderInline(line)}</p>`);
    }
    closeLists();
    return html.join("");
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    if (res.status === 401) {
      toast("Session-token mangler eller er ugyldig. Åbn appen via Muse_Glimmer start.", 6000);
      throw new Error("Unauthorized");
    }
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try { const j = await res.json(); if (j.error) msg = j.error; } catch (_) {}
      throw new Error(msg);
    }
    return res.json();
  }

  function libraryButton(parent, label, action) {
    const button = document.createElement("button");
    button.textContent = label;
    button.onclick = async () => {
      button.disabled = true;
      try { await action(); } catch (e) { toast(e.message); }
      finally { button.disabled = false; }
    };
    parent.append(button);
  }

  function libraryItem(list, title, preview) {
    const row = document.createElement("details");
    const heading = document.createElement("summary");
    heading.textContent = title;
    const text = document.createElement("pre");
    text.textContent = preview;
    row.append(heading, text);
    list.append(row);
    return row;
  }

  async function loadSkills() {
    const {skills, staging} = await api("/api/skills");
    const list = $("skillsList");
    list.replaceChildren();
    for (const draft of staging) {
      const row = libraryItem(list, (draft.test_passed ? "Bestået · " : "Fejl · ") + draft.name,
        [draft.skill_md, ...Object.values(draft.script_sources || {}), draft.test_code, draft.test_output].join("\n\n"));
      for (const action of draft.test_passed ? ["approve", "reject"] : ["reject"]) {
        libraryButton(row, action === "approve" ? "Godkend" : "Afvis", async () => {
          if (action === "approve" && skills.some(s => s.name === draft.name) &&
              !confirm("Erstat den eksisterende skill?")) return;
          await api("/api/skills/staging/" + draft.id + "/" + action, {method: "POST", body: "{}"});
          await loadSkills();
        });
      }
    }
    for (const skill of skills) {
      const row = libraryItem(list, skill.name + (skill.enabled ? "" : " · fra"), skill.content_preview);
      libraryButton(row, skill.enabled ? "Deaktivér" : "Aktivér", async () => {
        await api("/api/skills/" + skill.name, {method: "PATCH", body: JSON.stringify({enabled: !skill.enabled})});
        await loadSkills();
      });
    }
  }
  $("skillsPanel").ontoggle = () => {
    if ($("skillsPanel").open) loadSkills().catch(e => toast(e.message));
  };

  async function loadNotes() {
    const query = $("noteSearch").value.trim();
    const {notes} = await api("/api/memory" + (query ? "/search?q=" + encodeURIComponent(query) : ""));
    const list = $("notesList");
    list.replaceChildren();
    for (const note of notes) {
      const row = libraryItem(list, (note.pinned ? "★ " : "") + note.title, note.content);
      async function change(method, body) {
        await api("/api/memory/" + note.id, {method, body: JSON.stringify(body)});
        await loadNotes();
      }
      libraryButton(row, note.pinned ? "Frigør" : "Fastgør", () => change("PATCH", {pinned: !note.pinned}));
      libraryButton(row, "Redigér", async () => {
        const title = prompt("Titel", note.title);
        if (!title) return;
        const content = prompt("Indhold", note.content);
        if (content) await change("PATCH", {title, content});
      });
      libraryButton(row, "Slet", async () => {
        if (confirm("Slet denne note?")) await change("DELETE");
      });
    }
  }
  $("notesPanel").ontoggle = () => {
    if ($("notesPanel").open) loadNotes().catch(e => toast(e.message));
  };
  $("noteSearch").oninput = () => loadNotes().catch(e => toast(e.message));
  libraryButton($("noteActions"), "Ny note", async () => {
    const title = prompt("Titel");
    if (!title) return;
    const content = prompt("Indhold");
    if (!content) return;
    await api("/api/memory", {method: "POST", body: JSON.stringify({title, content})});
    $("noteSearch").value = "";
    await loadNotes();
  });

  // ===== Live Turn State & Stopwatch (Fase 6 Del 2) =====
  let latestWork = {};
  function renderWork(w = {}) {
    latestWork = w;
    const panel = $("workPanel");
    panel.hidden = !w.state;
    const labels = {running:"Arbejder", turn_done:"Afsluttet", turn_error:"Fejl", turn_aborted:"Stoppet", interrupted:"Afbrudt ved nedlukning"};
    $("workCaption").textContent = [labels[w.state], w.round && "Trin " + w.round, w.tools && w.tools + " værktøjskald",
        w.elapsed && fmtSec(w.elapsed), w.verified && "Kontrol bestået"].filter(Boolean).join(" · ");
    const body = $("workEvidence");
    body.replaceChildren();
    function line(text, cls) {
      const row = document.createElement("div");
      row.textContent = text;
      if (cls) row.className = cls;
      body.append(row);
    }
    const marks = {done:"✓",in_progress:"●",failed:"×",pending:"○",skipped:"–"};
    for (const step of w.plan || []) line((marks[step.status] || "○") + " " + step.title);
    for (const ext of w.formats || []) {
      const found = (w.checked || []).some(path => path.toLowerCase().endsWith(ext));
      line((found && w.verified ? "✓ Kontrolleret " : "○ Ønsket ") + ext);
    }
    for (const text of [...(w.checks || []), ...(w.checked || [])]) line(text);
    for (const text of w.failures || []) line(text,"workError");
    if (w.equation) line(w.equation.ok ? "Enheder og tal stemmer i seneste ligning" :
      (w.equation.same_units ? "Seneste ligning har afvigelse " + w.equation.residual : "Seneste ligning har forskellige enheder"), w.equation.ok ? "" : "workError");
    if (w.review) line("Ekstra gennemgang · " + (w.review.limitations || (w.review.issues?.length ? "Se bemærkninger ovenfor" : "Ingen yderligere bemærkninger")));
    if (w.error) line(w.error,"workError");
    if (w.state==="interrupted") line("Arbejdet blev afbrudt. Gennemgå filerne, og send ‘fortsæt’ for at arbejde videre.");
    const metrics = [w.tool_seconds && fmtSec(w.tool_seconds) + " i værktøjer", w.tok_s && w.tok_s + " tok/s", w.draft > 0 && w.accepted != null && Math.round(w.accepted*100/w.draft) + " % kladdeaccept",
      w.cache != null && w.cache + " cachede tokens", $("statGpu").textContent, $("statRam").textContent];
    line(metrics.filter(Boolean).join(" · "), "workMetrics");
    if (w.prefix==="skipped") line("Prefix kunne ikke genbruges. Se serverloggen.","workError");
    if (w.draftWarning) line("Ingen registrerede DFlash-udkast i to længere svar.","workError");
    $("steerForm").hidden = w.state!=="running";
    $("continueWork").hidden = !["turn_error","turn_aborted","interrupted"].includes(w.state);
    $("lessonForm").hidden = !w.suggestion || w.state!=="turn_done";
    $("lessonText").textContent = w.suggestion || "";
    $("zipResults").hidden = !w.outputs?.length;
    if (["turn_error","interrupted"].includes(w.state)) panel.open = true;
  }
  $("steerForm").onsubmit = async ev => {
    ev.preventDefault();
    try {
      await api("/api/chats/"+state.activeChatId+"/steer", {method:"POST",body:JSON.stringify({turn_id:state.activeTurnId,text:$("steerText").value})});
      $("steerText").value = "";
      toast("Tilføjet til næste trin");
    } catch { toast("Kunne ikke tilføje beskeden. Send den som opfølgning."); }
  };
  $("lessonForm").onclick = async ev => {
    const choice = ev.target.dataset.choice;
    if (!choice) return;
    try {
      await api("/api/chats/"+state.activeChatId+"/lesson", {method:"POST",body:JSON.stringify({turn_id:latestWork.turn_id,approve:choice==="yes"})});
      $("lessonForm").hidden = true;
      delete latestWork.suggestion;
      toast(choice==="yes"?"Erfaring gemt i Hukommelse":"Forslag afvist");
    } catch(e) { toast(e.message); }
  };
  $("continueWork").onclick = () => {
    const input = $("promptInput");
    if (!input.value.trim()) input.value = "Fortsæt fra sidste trin. Kontrollér filerne og de resterende krav før aflevering.";
    input.focus();
    input.dispatchEvent(new Event("input"));
  };
  $("zipResults").onclick = () => { window.location.href = "/api/chats/"+state.activeChatId+"/sandbox/download-zip?scope=outputs"; };

  function startTurnUI(turnId = null) {
    state.streaming = true;
    renderWork();
    $("roundCount").textContent = "";
    $("newChatBtn").disabled = true;
    state.activeTurnId = turnId;
    state.turnStartedAt = Date.now();
    state.phaseStartedAt = Date.now();
    state.phaseName = "preparing";
    state.phaseText = "Tæller tokens / forbereder kontekst…";
    $("sendBtn").classList.add("hidden");
    $("sendBtn").disabled = true;
    $("stopBtn").classList.remove("hidden");
    $("liveStatusBar").classList.remove("hidden");
    updateStopwatch();
    if (state.stopwatchTimer) clearInterval(state.stopwatchTimer);
    state.stopwatchTimer = setInterval(updateStopwatch, 200);
  }

  function setLivePhase(phase, detail, phaseElapsedS = null) {
    if (phase && phase !== state.phaseName) {
      state.phaseName = phase;
      state.phaseStartedAt = phaseElapsedS != null ? Date.now() - phaseElapsedS * 1000 : Date.now();
    }
    if (detail) state.phaseText = detail;
    updateStopwatch();
  }

  function updateStopwatch() {
    if (!state.streaming) return;
    const totMs = Date.now() - state.turnStartedAt;
    const phSec = Math.max(0, (Date.now() - state.phaseStartedAt) / 1000);
    let label = state.phaseText || "Arbejder…";
    if (state.phaseName === "thinking" || state.phaseName === "tool" || state.phaseName === "compacting") {
      if (!label.includes("(")) label = `${label} (${fmtSec(phSec)})`;
    }
    $("liveStatusText").textContent = label;
    $("liveStopwatch").textContent = fmtClock(totMs);
  }

  function endTurnUI() {
    state.streaming = false;
    $("newChatBtn").disabled = false;
    state.activeTurnId = null;
    if (state.stopwatchTimer) { clearInterval(state.stopwatchTimer); state.stopwatchTimer = null; }
    $("liveStatusBar").classList.add("hidden");
    $("stopBtn").classList.add("hidden");
    $("sendBtn").classList.remove("hidden");
    $("sendBtn").disabled = state.reloading;
    if (!state.reloading) setBanner("");
  }

  function updateContextIndicator(usage) {
    if (!usage) return;
    const total = Number(usage.total_tokens || 0);
    const maxCtx = Number(usage.max_context_tokens || state.activeMaxCtx || state.physicalCtx || 16384);
    state.activeMaxCtx = maxCtx;
    if (usage.physical_ctx) state.physicalCtx = Number(usage.physical_ctx);
    const pct = Math.min(100, Math.round((total / Math.max(maxCtx, 1)) * 100));
    $("statCtx").textContent = `${fmtNum(total)} / ${fmtNum(maxCtx)} tok (${pct} %)`;
    const fill = $("ctxBarFill");
    fill.style.width = `${pct}%`;
    fill.className = "ctx-bar-fill " + (pct > 85 ? "red" : pct >= 70 ? "yellow" : "green");
    if (usage.auto_compact_enabled !== undefined) $("autoCompactToggle").checked = !!usage.auto_compact_enabled;
    if (usage.mid_stream_compact_enabled !== undefined) $("midStreamToggle").checked = !!usage.mid_stream_compact_enabled;
    if (usage.auto_compact_threshold !== undefined) {
      const pVal = String(Math.round(usage.auto_compact_threshold * 100));
      if (["75", "80", "85", "90"].includes(pVal)) $("compactThreshSelect").value = pVal;
    }
    if (usage.keep_recent_turns !== undefined) $("keepTurnsInput").value = String(usage.keep_recent_turns);
  }

  function getSnapOptions() { return state.safeCtxOptions[state.profile] || [4096, 8192, 16384, 32768]; }

  function renderSnapSlider(selectedCtx) {
    const opts = getSnapOptions();
    let idx = opts.indexOf(Number(selectedCtx));
    if (idx === -1) idx = Math.max(0, opts.indexOf(state.physicalCtx));
    if (idx === -1) idx = 0;
    const ctxVal = opts[idx];
    state.pendingCtx = ctxVal;
    const slider = $("ctxSnapSlider");
    slider.min = "0"; slider.max = String(opts.length - 1); slider.step = "1"; slider.value = String(idx);
    $("ctxSnapValue").textContent = `${fmtK(ctxVal)} (${fmtNum(ctxVal)} tok)`;
    const ticks = $("ctxSnapTicks");
    ticks.innerHTML = "";
    opts.forEach((v) => {
      const sp = document.createElement("span");
      sp.className = "snap-tick" + (v === ctxVal ? (v === state.physicalCtx ? " active" : " pending") : "");
      sp.textContent = fmtK(v);
      sp.addEventListener("click", () => renderSnapSlider(v));
      ticks.appendChild(sp);
    });
    const gpu = (state.ctxRamEst[state.profile] || {})[String(ctxVal)];
    const free = (state.ctxFreeEst[state.profile] || {})[String(ctxVal)];
    $("ctxSnapRamHint").textContent = gpu
      ? `Estimeret GPU: ~${fmtNum(gpu)} MiB · Fri RAM: ~${fmtNum(free || 0)} MiB (${state.profile})`
      : `Profil: ${state.profile}`;
    $("ctxConfirmRow").classList.toggle("hidden", ctxVal === state.physicalCtx);
  }

  function setBanner(text) {
    const el = $("compactBanner");
    if (text) { el.textContent = text; el.classList.remove("hidden"); }
    else el.classList.add("hidden");
  }

  function setReloading(on, msg = "") {
    state.reloading = on;
    $("sendBtn").disabled = on || state.streaming;
    $("ctxConfirmBtn").disabled = on;
    setBanner(on ? msg : "");
  }

  // ===== Cards =====
  function makeThinkingCard(initialText = "", open = false, label = "Thinking") {
    const det = document.createElement("details");
    det.className = "think-card" + (open ? " active" : "");
    det.open = open;
    const sum = document.createElement("summary");
    sum.textContent = label;
    const body = document.createElement("div");
    body.className = "think-body";
    body.textContent = initialText;
    det.appendChild(sum);
    det.appendChild(body);
    return { el: det, body, sum };
  }

  function makeToolCard(name, argsOrResult, env, summarySuffix = "") {
    const det = document.createElement("details");
    det.className = `tool-card ${env === "host" ? "host" : ""}`;
    const sum = document.createElement("summary");
    sum.textContent = `[${env === "host" ? "Host" : "Sandkasse"}] ${name}${summarySuffix}`;
    const pre = document.createElement("pre");
    pre.textContent = typeof argsOrResult === "string" ? argsOrResult : JSON.stringify(argsOrResult, null, 2);
    det.appendChild(sum);
    det.appendChild(pre);
    return { el: det, sum, pre };
  }

  function makeDownloadCards(files, chatId) {
    const wrap = document.createElement("div");
    wrap.className = "download-cards";
    for (const f of files || []) {
      const card = document.createElement("div");
      card.className = "download-card";
      const ext = (f.ext || f.path.split(".").pop() || "fil").replace(/^\./, "").toUpperCase();
      card.innerHTML = `<span class="dl-badge">${escHtml(ext)}</span><div class="dl-info"><div class="dl-name" title="${escHtml(f.path)}">${escHtml(f.name || f.path)}</div><div class="dl-size">${fmtBytes(f.size)} · /workspace/${escHtml(f.path)}</div></div><div class="dl-actions"></div>`;
      const acts = card.querySelector(".dl-actions");
      const pvBtn = document.createElement("button");
      pvBtn.className = "pill-btn sm"; pvBtn.textContent = "Vis";
      pvBtn.addEventListener("click", () => {
        $("artifactPane").classList.remove("hidden");
        openSandboxFile(f.path, chatId);
      });
      const dlBtn = document.createElement("button");
      dlBtn.className = "pill-btn sm safe-outline"; dlBtn.textContent = "Download";
      dlBtn.addEventListener("click", () => {
        window.location.href = `/api/chats/${encodeURIComponent(chatId)}/sandbox/file?path=${encodeURIComponent(f.path)}&download=1`;
      });
      acts.appendChild(pvBtn);
      acts.appendChild(dlBtn);
      wrap.appendChild(card);
    }
    return wrap;
  }

  function makeCompactionCard(comp) {
    const det = document.createElement("details");
    det.className = "compaction-card";
    const sum = document.createElement("summary");
    const focusNote = comp.custom_instructions ? ` · fokus: ${comp.custom_instructions.slice(0, 40)}` : "";
    sum.textContent = `Samtale komprimeret: ${fmtNum(comp.tokens_before)} → ${fmtNum(comp.tokens_after)} tokens${focusNote}`;
    const body = document.createElement("div");
    body.className = "compaction-body";
    const ta = document.createElement("textarea");
    ta.value = comp.summary_text || "";
    const actions = document.createElement("div");
    actions.className = "compaction-actions";
    const saveBtn = document.createElement("button"); saveBtn.className = "pill-btn"; saveBtn.textContent = "Gem resumé";
    const undoBtn = document.createElement("button"); undoBtn.className = "pill-btn"; undoBtn.style.borderColor = "var(--danger)"; undoBtn.style.color = "var(--danger)"; undoBtn.textContent = "Fortryd";
    saveBtn.addEventListener("click", async () => {
      try {
        await api(`/api/compactions/${comp.id}`, { method: "PATCH", body: JSON.stringify({ summary_text: ta.value }) });
        toast("Resumé opdateret");
        if (state.activeChatId) openChat(state.activeChatId);
      } catch (e) { toast(`Fejl: ${e.message}`, 5000); }
    });
    undoBtn.addEventListener("click", async () => {
      if (!confirm("Fortryd denne komprimering? (Ingen beskeder slettes.)")) return;
      try {
        await api(`/api/compactions/${comp.id}`, { method: "DELETE" });
        toast("Komprimering fortrudt");
        if (state.activeChatId) openChat(state.activeChatId);
      } catch (e) { toast(`Fejl: ${e.message}`, 5000); }
    });
    actions.appendChild(undoBtn); actions.appendChild(saveBtn);
    body.appendChild(ta); body.appendChild(actions);
    det.appendChild(sum); det.appendChild(body);
    return det;
  }

  // ===== Airlock Right Pane (Fase 6 Del 3) =====
  function renderSandboxPane(sb) {
    if (!sb) return;
    state.sandboxInfo = sb;
    const totalFiles = (sb.uploads || []).length + (sb.outputs || []).length + (sb.workspace || []).length;
    $("fileCountBadge").textContent = String(totalFiles);
    $("paneQuotaSub").textContent = `${fmtBytes(sb.used_bytes)} / ${fmtBytes(sb.quota_bytes)} · 0 host-adgang`;
    $("ttlExpiryLabel").textContent = fmtExpiry(sb);
    if (sb.ttl_key) $("ttlSelect").value = sb.ttl_key;
    $("expiredNotice").classList.toggle("hidden", !sb.expired_note);
    renderFileSection($("uploadList"), sb.uploads || [], { canDelete: true, emptyMsg: "Ingen uploadede filer endnu" });
    renderFileSection($("outputList"), sb.outputs || [], { canDelete: true, emptyMsg: "Ingen eksporterede resultater endnu" });
    renderFileSection($("workspaceList"), sb.workspace || [], { canDelete: true, emptyMsg: "Ingen arbejdsfiler endnu" });
  }

  function renderFileSection(container, files, { canDelete = false, emptyMsg = "Tom" } = {}) {
    container.innerHTML = "";
    if (!files.length) {
      container.innerHTML = `<div class="file-empty">${escHtml(emptyMsg)}</div>`;
      return;
    }
    for (const f of files) {
      const row = document.createElement("div");
      row.className = "file-item" + (state.lastFilePath === f.path ? " active" : "");
      row.innerHTML = `<span class="file-item-name" title="${escHtml(f.path)}">${escHtml(f.name || f.path)}</span><span class="file-item-size">${fmtBytes(f.size)}</span><span class="file-item-acts"></span>`;
      row.addEventListener("click", (ev) => {
        if (ev.target.closest(".mini-btn")) return;
        openSandboxFile(f.path);
      });
      const acts = row.querySelector(".file-item-acts");
      const dl = document.createElement("button");
      dl.className = "mini-btn"; dl.title = "Download"; dl.textContent = "↓";
      dl.addEventListener("click", () => {
        if (!state.activeChatId) return;
        window.location.href = `/api/chats/${encodeURIComponent(state.activeChatId)}/sandbox/file?path=${encodeURIComponent(f.path)}&download=1`;
      });
      acts.appendChild(dl);
      if (canDelete) {
        const del = document.createElement("button");
        del.className = "mini-btn"; del.title = "Slet fil"; del.textContent = "✕";
        del.addEventListener("click", async () => {
          if (!state.activeChatId) return;
          try {
            const res = await api(`/api/chats/${encodeURIComponent(state.activeChatId)}/sandbox/file?path=${encodeURIComponent(f.path)}`, { method: "DELETE" });
            if (state.lastFilePath === f.path) clearViewer();
            renderSandboxPane(res.sandbox);
            toast(`Slettede ${f.name || f.path}`);
          } catch (e) { toast(`Fejl: ${e.message}`, 4000); }
        });
        acts.appendChild(del);
      }
      container.appendChild(row);
    }
  }

  function clearViewer() {
    state.lastFilePath = null;
    state.lastFileContent = "";
    $("viewerPath").textContent = "Vælg en fil";
    $("fileViewerHost").innerHTML = `<pre id="fileViewer" class="file-viewer"><code>Ingen fil valgt.</code></pre>`;
    $("copyFileBtn").disabled = true;
    $("downloadFileBtn").disabled = true;
  }

  async function refreshFiles() {
    if (!state.activeChatId) return;
    try { renderSandboxPane(await api(`/api/chats/${encodeURIComponent(state.activeChatId)}/sandbox/files`)); } catch (_) {}
  }

  async function openSandboxFile(relPath, explicitChatId = null) {
    const cid = explicitChatId || state.activeChatId;
    if (!cid) return;
    try {
      const d = await api(`/api/chats/${encodeURIComponent(cid)}/sandbox/file?path=${encodeURIComponent(relPath)}`);
      state.lastFilePath = d.path;
      state.lastFileContent = d.content || "";
      $("viewerPath").textContent = d.path + (d.truncated ? " (afkortet)" : "");
      const host = $("fileViewerHost");
      if (d.ext===".pdf") {
        const frame=document.createElement("iframe");
        frame.title="PDF-visning";
        frame.src="/api/chats/"+encodeURIComponent(cid)+"/sandbox/file?path="+encodeURIComponent(d.path)+"&raw=1";
        host.replaceChildren(frame);
        $("copyFileBtn").disabled=true;
      } else if (d.is_image) {
        const rawUrl = `/api/chats/${encodeURIComponent(cid)}/sandbox/file?path=${encodeURIComponent(d.path)}&raw=1&t=${Date.now()}`;
        host.innerHTML = `<div class="preview-img-wrap"><img src="${rawUrl}" alt="${escHtml(d.name || d.path)}" /></div>`;
        $("copyFileBtn").disabled = true;
      } else if (d.is_csv && Array.isArray(d.csv_rows) && d.csv_rows.length) {
        const head = d.csv_rows[0] || [];
        const bodyRows = d.csv_rows.slice(1);
        let html = '<div class="csv-table-wrap"><table class="csv-table"><thead><tr>' + head.map((c) => `<th>${escHtml(c)}</th>`).join("") + "</tr></thead><tbody>";
        for (const r of bodyRows) html += "<tr>" + r.map((c) => `<td>${escHtml(c)}</td>`).join("") + "</tr>";
        html += "</tbody></table>" + (d.csv_truncated ? '<div class="file-empty" style="margin-top:6px">Viser de første 80 rækker</div>' : "") + "</div>";
        host.innerHTML = html;
        $("copyFileBtn").disabled = false;
      } else if (d.binary) {
        host.innerHTML = `<pre class="file-viewer"><code>Binær fil (${fmtBytes(d.size)}) — brug Download-knappen for at hente filen.</code></pre>`;
        $("copyFileBtn").disabled = true;
      } else {
        const ext = (d.path.split(".").pop() || "").toLowerCase();
        host.innerHTML = `<pre class="file-viewer"><code>${highlightCode(state.lastFileContent, ext)}</code></pre>`;
        $("copyFileBtn").disabled = false;
      }
      $("downloadFileBtn").disabled = false;
      refreshFiles();
    } catch (e) { toast(e.message, 4500); }
  }

  async function uploadFilesToSandbox(fileList) {
    if (!fileList || !fileList.length) return;
    const files = Array.from(fileList);
    if (!state.activeChatId) await createNewChat("sandbox");
    const cid = state.activeChatId;
    let sawImage = false;
    let lastSb = null;
    for (const file of files) {
      try {
        const res = await fetch(`/api/chats/${encodeURIComponent(cid)}/sandbox/upload?filename=${encodeURIComponent(file.name)}`, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": file.type || "application/octet-stream" },
          body: file,
        });
        if (!res.ok) {
          let errMsg = `HTTP ${res.status}`;
          try { const j = await res.json(); if (j.error) errMsg = j.error; } catch (_) {}
          throw new Error(errMsg);
        }
        const data = await res.json();
        if (data.has_image) sawImage = true;
        if (data.sandbox) lastSb = data.sandbox;
      } catch (e) {
        toast(`Upload fejlede (${file.name}): ${e.message}`, 5500);
      }
    }
    if (lastSb) {
      renderSandboxPane(lastSb);
      $("artifactPane").classList.remove("hidden");
      toast(`Uploadede ${files.length} fil(er) til /workspace/uploads/`);
    }
    if (sawImage) $("imageNoteBanner").classList.remove("hidden");
  }

  // ===== Chats =====
  function groupBucket(ts) {
    const d = new Date(ts * 1000), now = new Date();
    const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    if (d.getTime() >= startToday) return "I dag";
    if (d.getTime() >= startToday - 86400 * 1000) return "I går";
    return "Tidligere";
  }

  function renderChatList() {
    const el = $("chatList");
    el.innerHTML = "";
    const pinned = state.chats.filter((c) => c.pinned);
    const rest = state.chats.filter((c) => !c.pinned);
    const groups = [];
    if (pinned.length) groups.push(["Fastgjorte", pinned]);
    for (const label of ["I dag", "I går", "Tidligere"]) {
      const items = rest.filter((c) => groupBucket(c.updated_at) === label);
      if (items.length) groups.push([label, items]);
    }
    if (!groups.length) {
      el.innerHTML = `<div class="chat-group-label">${state.archivedView ? "Ingen arkiverede chats" : "Ingen chats endnu"}</div>`;
      return;
    }
    for (const [label, items] of groups) {
      const lbl = document.createElement("div"); lbl.className = "chat-group-label"; lbl.textContent = label;
      el.appendChild(lbl);
      for (const c of items) {
        const row = document.createElement("div");
        row.className = "chat-item" + (c.id === state.activeChatId ? " active" : "");
        row.innerHTML = `<button type="button" class="chat-item-title">${escHtml(c.title)}</button><span class="chat-item-actions"><button class="mini-btn" data-act="pin" title="${c.pinned ? "Frigør" : "Fastgør"}">${c.pinned ? "★" : "☆"}</button><button class="mini-btn" data-act="arch" title="${c.archived ? "Gendan" : "Arkivér"}">▢</button><button class="mini-btn" data-act="del" title="Slet">✕</button></span>`;
        if (c.running) row.classList.add("running");
        row.addEventListener("click", (ev) => {
          if (state.streaming) { toast("Stop den aktuelle opgave før du skifter samtale."); return; }
          const btn = ev.target.closest(".mini-btn");
          if (btn) { ev.stopPropagation(); handleChatAction(c, btn.dataset.act); }
          else openChat(c.id);
        });
        el.appendChild(row);
      }
    }
  }

  async function handleChatAction(chat, act) {
    if (act === "pin") await api(`/api/chats/${chat.id}`, { method: "PATCH", body: JSON.stringify({ pinned: !chat.pinned }) });
    else if (act === "arch") {
      await api(`/api/chats/${chat.id}`, { method: "PATCH", body: JSON.stringify({ archived: !chat.archived }) });
      if (chat.id === state.activeChatId) { state.activeChatId = null; state.activeChat = null; renderActiveChat(); }
    } else if (act === "del") {
      if (!confirm(`Slet "${chat.title}" (inkl. chattens sandkasse-filer)?`)) return;
      await api(`/api/chats/${chat.id}`, { method: "DELETE" });
      if (chat.id === state.activeChatId) { state.activeChatId = null; state.activeChat = null; clearViewer(); renderActiveChat(); }
    }
    await loadChats();
  }

  async function loadChats() {
    const q = encodeURIComponent(state.search || "");
    const arch = state.archivedView ? "1" : "0";
    state.chats = (await api(`/api/chats?q=${q}&archived=${arch}`)).chats || [];
    renderChatList();
  }

  async function createNewChat(mode = "sandbox") {
    const chat = await api("/api/chats", {
      method: "POST",
      body: JSON.stringify({ title: "Ny chat", mode, workdir: state.defaultWorkdir, reasoning_effort: $("effortSelect").value, max_context_tokens: state.physicalCtx }),
    });
    state.activeChatId = chat.id;
    renderWork();
    state.activeChat = { ...chat, messages: [], compactions: [] };
    clearViewer();
    await loadChats();
    renderActiveChat();
    applyModeUI(chat.mode);
    if (mobile.matches) $("sidebar").classList.add("collapsed");
    if (chat.sandbox) renderSandboxPane(chat.sandbox);
    updateContextIndicator({ total_tokens: 0, max_context_tokens: chat.max_context_tokens, physical_ctx: state.physicalCtx, auto_compact_enabled: chat.auto_compact_enabled, mid_stream_compact_enabled: chat.mid_stream_compact_enabled, auto_compact_threshold: chat.auto_compact_threshold, keep_recent_turns: chat.keep_recent_turns });
    return chat;
  }

  async function openChat(id) {
    const chat = await api(`/api/chats/${id}`);
    if (mobile.matches) $("sidebar").classList.add("collapsed");
    state.activeChatId = chat.id;
    state.activeChat = chat;
    clearViewer();
    renderChatList();
    renderActiveChat();
    applyModeUI(chat.mode);
    $("effortSelect").value = chat.reasoning_effort || "low";
    $("workdirInput").value = chat.workdir || state.defaultWorkdir;
    if (chat.context_usage) updateContextIndicator(chat.context_usage);
    renderWork(chat.work);
    if (chat.active_turn && !state.streaming) followTurn(id, chat.active_turn);
    if (!chat.active_turn && chat.last_turn?.event === "turn_error")
      showFailure($("messages"), chat.last_turn.error);
    if (chat.sandbox) renderSandboxPane(chat.sandbox);
  }

  async function followTurn(id, active) {
    startTurnUI(active.turn_id);
    state.turnStartedAt = Date.now() - active.total_elapsed_s * 1000;
    try {
      while (state.activeChatId === id && state.activeTurnId === active.turn_id) {
        const {turn} = await api("/api/chats/" + id + "/progress");
        if (!turn || turn.turn_id !== active.turn_id) {
          endTurnUI();
          await openChat(id);
          await loadChats();
          return;
        }
        $("roundCount").textContent = turn.round ? "Trin " + turn.round : "";
        renderWork(turn.work);
        setLivePhase(turn.phase, turn.detail, turn.phase_elapsed_s);
        await new Promise(resolve => setTimeout(resolve, 2000));
      }
    } catch (e) {
      endTurnUI();
      toast(e.message);
    }
  }

  function showFailure(target, message) {
    const notice = document.createElement("p");
    notice.className = "turn-failure";
    notice.setAttribute("role", "alert");
    notice.textContent = message || "Opgaven blev afbrudt.";
    target.append(notice);
    scrollBottom();
  }

  function applyModeUI(mode) {
    document.querySelectorAll(".mode-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === mode));
    $("envStrip").className = `env-strip ${mode}`;
    $("sandboxControls").classList.toggle("hidden", mode !== "sandbox");
    $("hostControls").classList.toggle("hidden", mode !== "host");
    $("chatControls").classList.toggle("hidden", mode !== "chat");
    $("resetSandboxBtn").classList.toggle("hidden", mode !== "sandbox");
    $("composerUploadBtn").classList.toggle("hidden", mode !== "sandbox");
    if (mode === "host") settings(true);
    const envEl = $("statEnv");
    if (mode === "sandbox") { envEl.textContent = "Sandkasse"; envEl.className = "stat-item stat-env safe"; }
    else if (mode === "host") { envEl.textContent = "Host PC"; envEl.className = "stat-item stat-env danger"; }
    else { envEl.textContent = "Chat"; envEl.className = "stat-item stat-env"; }
  }

  function renderActiveChat() {
    const box = $("messages");
    box.innerHTML = "";
    const chat = state.activeChat;
    if (!chat) {
      $("chatTitleInput").value = "Ny chat";
      $("expiredNotice").classList.add("hidden");
      showWelcome(box);
      return;
    }
    $("chatTitleInput").value = chat.title;
    const msgs = chat.messages || [];
    const compByMsg = {};
    for (const c of chat.compactions || []) compByMsg[c.compacted_up_to_message_id] = c;
    if (!msgs.length) {
      showWelcome(box);
      return;
    }
    for (const m of msgs) {
      if (m.role === "user" && m.meta?.auto_verify) {
        box.appendChild(makeThinkingCard(m.content, false, "Automatisk kontrol fandt fejl").el);
      } else if (m.role === "user") {
        const div = document.createElement("div"); div.className = "msg-user"; div.textContent = m.content;
        box.appendChild(div);
      } else if (m.role === "assistant") {
        const wrap = document.createElement("div"); wrap.className = "msg-assistant";
        if (m.reasoning_content) {
          const tLabel = m.meta && m.meta.thinking_duration_s != null
            ? `Tænkte i ${fmtSec(m.meta.thinking_duration_s)}`
            : "Thinking";
          wrap.appendChild(makeThinkingCard(m.reasoning_content, false, tLabel).el);
        }
        if (m.content) {
          const md = document.createElement("div"); md.className = "md-body"; md.innerHTML = renderMarkdown(m.content);
          wrap.appendChild(md);
        }
        if (m.meta && m.meta.paused_mid_stream) {
          const n = document.createElement("div"); n.className = "pause-notice";
          n.textContent = `Pauset midt i generering ved ${m.meta.pct || 92} % af kontekstvinduet — gemt i resuméet herunder.`;
          wrap.appendChild(n);
        } else if (m.meta && m.meta.tok_s) {
          const meta = document.createElement("div"); meta.className = "msg-meta";
          meta.textContent = `${m.meta.tok_s} tok/s · ${m.meta.total_tokens || 0} tok · ${m.meta.elapsed_s || 0}s`;
          wrap.appendChild(meta);
        }
        box.appendChild(wrap);
      } else if (m.role === "tool") {
        const env = (m.meta && m.meta.env) || "sandbox";
        let parsed = m.content;
        try { parsed = JSON.parse(m.content); } catch (_) {}
        const dur = m.meta && m.meta.duration_s != null ? ` (${fmtSec(m.meta.duration_s)})` : "";
        box.appendChild(makeToolCard(m.tool_name || "tool", parsed, env, `${dur} → resultat`).el);
        if (m.meta && Array.isArray(m.meta.outputs) && m.meta.outputs.length) {
          box.appendChild(makeDownloadCards(m.meta.outputs, chat.id));
        }
      }
      if (compByMsg[m.id]) box.appendChild(makeCompactionCard(compByMsg[m.id]));
    }
    scrollBottom();
  }

  let scrollPending = false;
  function scrollBottom() {
    if (scrollPending) return;
    scrollPending = true;
    requestAnimationFrame(() => {
      scrollPending = false;
      const wrap = $("messagesWrap");
      wrap.scrollTop = wrap.scrollHeight;
    });
  }
  function bindEmptyChips() {
    document.querySelectorAll(".chip").forEach((ch) => {
      ch.addEventListener("click", () => { $("promptInput").value = ch.dataset.prompt || ""; $("promptInput").focus(); });
    });
  }

  function showApprovalCard(container, ev) {
    const card = document.createElement("div");
    card.className = `approval-card ${ev.env === "sandbox" ? "sandbox" : ""}`;
    const envLabel = ev.env === "host" ? "HOST PC (ADVARSEL)" : "Sandkasse (netværk aktivt)";
    const title = document.createElement("div"); title.className = "approval-title";
    title.textContent = `${envLabel}: Godkend ${ev.name}? (${ev.workdir || ""})`;
    const pre = document.createElement("pre"); pre.className = "approval-preview";
    pre.innerHTML = highlightCode(ev.preview || "", ev.name === "run_command" ? "bash" : "diff");
    const actions = document.createElement("div"); actions.className = "approval-actions";
    const okBtn = document.createElement("button"); okBtn.className = "btn-approve"; okBtn.textContent = "Godkend";
    const denyBtn = document.createElement("button"); denyBtn.className = "btn-deny"; denyBtn.textContent = "Afvis";
    const send = async (decision) => {
      okBtn.disabled = true; denyBtn.disabled = true;
      await api(`/api/approvals/${ev.approval_id}`, { method: "POST", body: JSON.stringify({ decision }) });
      title.textContent = `${ev.name} → ${decision === "approve" ? "Godkendt" : "Afvist"}`;
    };
    okBtn.addEventListener("click", () => send("approve"));
    denyBtn.addEventListener("click", () => send("deny"));
    actions.appendChild(okBtn); actions.appendChild(denyBtn);
    card.appendChild(title); card.appendChild(pre); card.appendChild(actions);
    container.appendChild(card);
    scrollBottom();
  }

  async function saveContextPrefs() {
    if (!state.activeChatId) return;
    try {
      const res = await api(`/api/chats/${state.activeChatId}/context`, {
        method: "PATCH",
        body: JSON.stringify({
          auto_compact_enabled: $("autoCompactToggle").checked,
          mid_stream_compact_enabled: $("midStreamToggle").checked,
          auto_compact_threshold: Number($("compactThreshSelect").value) / 100.0,
          keep_recent_turns: Math.max(1, Math.min(8, Number($("keepTurnsInput").value || 2))),
        }),
      });
      if (res.context_usage) updateContextIndicator(res.context_usage);
      toast("Auto-compact indstillinger gemt");
    } catch (e) { toast(`Fejl: ${e.message}`, 5000); }
  }

  async function confirmPhysicalCtxReload() {
    const targetCtx = state.pendingCtx;
    $("ctxPopover").classList.add("hidden");
    setReloading(true, `Genindlæser llama-server med ${fmtK(targetCtx)} (${fmtNum(targetCtx)} tok) kontekst…`);
    try {
      await api("/api/server/profile", {
        method: "POST",
        body: JSON.stringify({ profile: state.profile, ctx: targetCtx, active_chat_id: state.activeChatId || "" }),
      });
      state.physicalCtx = targetCtx;
      state.activeMaxCtx = targetCtx;
      toast(`Klar med ${fmtK(targetCtx)} kontekst (gemt som ny standard)`);
      await refreshStatus();
      if (state.activeChatId) await openChat(state.activeChatId);
    } catch (e) { toast(`Genindlæsning fejlede: ${e.message}`, 6000); }
    finally { setReloading(false); }
  }

  async function triggerManualCompact(custom = "") {
    if (!state.activeChatId) { toast("Åbn eller opret en chat først"); return; }
    setBanner("Komprimerer samtale…");
    $("ctxPopover").classList.add("hidden");
    try {
      const res = await api(`/api/chats/${state.activeChatId}/compact`, { method: "POST", body: JSON.stringify({ custom_instructions: custom }) });
      if (res.skipped) toast(res.reason || "Intet at komprimere");
      else toast(`Komprimeret: ${fmtNum(res.tokens_before)} → ${fmtNum(res.tokens_after)} tok`);
      await openChat(state.activeChatId);
    } catch (e) { toast(`Komprimering fejlede: ${e.message}`, 6000); }
    finally { setBanner(""); }
  }

  // ===== Streaming Send (strict turn_id timeline) =====
  async function sendMessage() {
    if (state.streaming || state.reloading) return;
    const text = $("promptInput").value.trim();
    if (!text) return;
    $("promptInput").value = "";

    const mode = document.querySelector(".mode-btn.active")?.dataset.mode || "sandbox";
    if (!state.activeChatId) await createNewChat(mode);
    const chatId = state.activeChatId;
    const isCompactCmd = text === "/compact" || text.startsWith("/compact ");

    const box = $("messages");
    if (!isCompactCmd) {
      const empty = box.querySelector(".empty-state");
      if (empty) empty.remove();
      const userDiv = document.createElement("div"); userDiv.className = "msg-user"; userDiv.textContent = text;
      box.appendChild(userDiv);
      scrollBottom();
    }

    startTurnUI();

    // Persistent chronological timeline container for the entire turn (never cleared across rounds!)
    const timelineEl = document.createElement("div");
    timelineEl.className = "turn-timeline";
    box.appendChild(timelineEl);

    const thinkSteps = {}; // step -> {el, body, sum, text}
    const contentSteps = {}; // step -> {el, text}
    const toolCards = {}; // tc_id -> {el, sum, pre, name, env}
    let sawTerminal = false;
    const background = mode === "sandbox" && $("backgroundToggle").checked;

    const getOrMakeThink = (step) => {
      if (!thinkSteps[step]) {
        const card = makeThinkingCard("", false, "Tænker…");
        card.el.classList.add("active");
        timelineEl.appendChild(card.el);
        thinkSteps[step] = { ...card, text: "" };
      }
      return thinkSteps[step];
    };
    const getOrMakeContent = (step) => {
      if (!contentSteps[step]) {
        const el = document.createElement("div");
        el.className = "md-body";
        timelineEl.appendChild(el);
        contentSteps[step] = { el, text: "" };
      }
      return contentSteps[step];
    };

    try {
      const resp = await fetch("/api/chat/stream", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chat_id: chatId,
          message: text,
          background,
          quality: $("qualitySelect").value,
          mode,
          reasoning_effort: $("effortSelect").value,
          workdir: $("workdirInput").value || state.defaultWorkdir,
        }),
      });
      if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);

      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) !== -1) {
          const block = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          let evName = "message", dataRaw = "";
          for (const line of block.split("\n")) {
            if (line.startsWith("event:")) evName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataRaw += line.slice(5).trim();
          }
          if (!dataRaw) continue;
          let ev = {};
          try { ev = JSON.parse(dataRaw); } catch (_) { continue; }
          if (ev.turn_id && !state.activeTurnId) state.activeTurnId = ev.turn_id;

          if (evName === "work") {
            renderWork(ev);
          } else if (evName === "steering") {
            const note=document.createElement("div");
            note.className="msg-user"; note.textContent=ev.text; timelineEl.append(note);
          } else if (evName === "meta") {
            $("chatTitleInput").value = ev.title || $("chatTitleInput").value;
            loadChats();
          } else if (evName === "round") {
            $("roundCount").textContent = "Trin " + ev.number;
          } else if (evName === "phase" || evName === "heartbeat") {
            setLivePhase(ev.phase, ev.detail, ev.phase_elapsed_s);
          } else if (evName === "compacting") {
            setLivePhase("compacting", ev.status || "Komprimerer samtale…");
            setBanner(ev.status || "Komprimerer samtale…");
          } else if (evName === "mid_stream_pause") {
            setBanner(ev.status || "Kontekst næsten fuld — pauser tænkning og komprimerer…");
            const n = document.createElement("div"); n.className = "pause-notice";
            n.textContent = ev.status || "Kontekst næsten fuld — pauser og komprimerer…";
            timelineEl.appendChild(n);
            scrollBottom();
          } else if (evName === "mid_stream_resume") {
            setBanner(ev.status || "Fortsætter automatisk…");
          } else if (evName === "mid_stream_limit") {
            setBanner("");
            const n = document.createElement("div"); n.className = "pause-notice";
            n.textContent = ev.message || "Nåede loftet for mid-stream auto-komprimering.";
            timelineEl.appendChild(n);
            toast(n.textContent, 6000);
          } else if (evName === "compacted") {
            setBanner("");
            if (ev.skipped) toast(ev.reason || "Intet at komprimere");
            else if (ev.compaction) {
              timelineEl.appendChild(makeCompactionCard(ev.compaction));
              toast(`Komprimeret: ${fmtNum(ev.tokens_before)} → ${fmtNum(ev.tokens_after)} tok`);
            }
            if (ev.context_usage) updateContextIndicator(ev.context_usage);
            scrollBottom();
          } else if (evName === "context_usage") {
            updateContextIndicator(ev);
          } else if (evName === "spec_inferred") {
            const det = document.createElement("details");
            det.className = "think-card";
            const sum = document.createElement("summary");
            sum.textContent = `Forstået opgave & antagelser (${Math.round(ev.latency_ms || 0)} ms)`;
            const body = document.createElement("div");
            body.className = "think-body";
            const lines = [];
            if (ev.inferred_goal) lines.push(`Mål: ${ev.inferred_goal}`);
            if (Array.isArray(ev.architecture_defaults) && ev.architecture_defaults.length) lines.push(`Standardvalg: ${ev.architecture_defaults.join(" · ")}`);
            if (Array.isArray(ev.edge_cases_and_checks) && ev.edge_cases_and_checks.length) lines.push(`Checks: ${ev.edge_cases_and_checks.join(" · ")}`);
            if (Array.isArray(ev.explicit_constraints) && ev.explicit_constraints.length) lines.push(`Strenge krav: ${ev.explicit_constraints.join(" · ")}`);
            if (Array.isArray(ev.assumptions) && ev.assumptions.length) lines.push(`Antagelser: ${ev.assumptions.join(" · ")}`);
            body.textContent = lines.join("\n");
            const litBtn = document.createElement("button");
            litBtn.className = "pill-btn sm";
            litBtn.textContent = "Kør bogstaveligt i stedet (/literal)";
            litBtn.style.marginTop = "6px";
            litBtn.addEventListener("click", () => {
              $("promptInput").value = `/literal ${ev.raw_prompt || ""}`;
              $("promptInput").focus();
            });
            body.appendChild(document.createElement("br"));
            body.appendChild(litBtn);
            det.appendChild(sum); det.appendChild(body);
            timelineEl.appendChild(det);
            scrollBottom();
          } else if (evName === "plan_updated") {
            let pCard = timelineEl.querySelector(".plan-card");
            if (!pCard) {
              pCard = document.createElement("details");
              pCard.className = "think-card plan-card";
              pCard.open = true;
              const s = document.createElement("summary");
              s.textContent = "Arbejdsplan (.muse_plan.md)";
              const b = document.createElement("div");
              b.className = "think-body";
              pCard.appendChild(s); pCard.appendChild(b);
              timelineEl.prepend(pCard);
            }
            const icon = { done: "☑", in_progress: "◐", failed: "✖", skipped: "⊘", pending: "☐" };
            pCard.querySelector(".think-body").textContent = (ev.steps || []).map((st) => `${icon[st.status] || "☐"} ${st.title} (${st.status})`).join("\n");
          } else if (evName === "verify_result") {
            const det = document.createElement("details");
            det.className = "think-card";
            det.open = !ev.ok;
            const sum = document.createElement("summary");
            sum.textContent = ev.ok
              ? `Auto-verifikation: OK (${(ev.checked_files || []).length} filer)`
              : ev.attempt >= ev.max_attempts ? "Slutkontrollen fandt stadig fejl"
              : `Auto-verifikation fandt fejl (forsøg ${ev.attempt}/${ev.max_attempts}) — retter…`;
            const body = document.createElement("div");
            body.className = "think-body";
            body.textContent = ev.ok ? (ev.checked_files || []).join(", ") : (ev.failures || []).join("\n");
            det.appendChild(sum); det.appendChild(body);
            timelineEl.appendChild(det);
            scrollBottom();
          } else if (evName === "step_thinking_start") {
            getOrMakeThink(ev.step ?? 0);
            scrollBottom();
          } else if (evName === "thinking") {
            const st = getOrMakeThink(ev.step ?? 0);
            st.text += ev.delta || "";
            st.body.textContent = st.text;
            scrollBottom();
          } else if (evName === "step_thinking_end") {
            const st = thinkSteps[ev.step ?? 0];
            if (st) {
              st.el.classList.remove("active");
              st.el.open = false;
              st.sum.textContent = `Tænkte i ${fmtSec(ev.duration_s)}`;
            }
          } else if (evName === "content") {
            const sc = getOrMakeContent(ev.step ?? 0);
            sc.text += ev.delta || "";
            if (!sc.frame) sc.frame = requestAnimationFrame(() => {
              sc.frame = null;
              sc.el.innerHTML = renderMarkdown(sc.text);
              scrollBottom();
            });
          } else if (evName === "stats") {
            if (ev.tok_s > 0) {
              const sNow = Number(ev.tok_s).toFixed(1).replace(".", ",");
              if (ev.live && ev.avg_tok_s > 0) {
                $("statSpeed").textContent = `${sNow} tok/s (ø ${Number(ev.avg_tok_s).toFixed(1).replace(".", ",")})`;
              } else {
                $("statSpeed").textContent = `${sNow} tok/s`;
              }
            }
            if (ev.total_tokens) updateContextIndicator(ev);
          } else if (evName === "assistant_saved") {
            if (ev.stats && ev.stats.tok_s && !ev.stats.paused_mid_stream && !ev.has_tool_calls) {
              const meta = document.createElement("div"); meta.className = "msg-meta";
              meta.textContent = `${ev.stats.tok_s} tok/s · ${ev.stats.total_tokens || 0} tok · ${ev.stats.elapsed_s || 0}s`;
              timelineEl.appendChild(meta);
            }
          } else if (evName === "tool_call") {
            const card = makeToolCard(ev.name, ev.args, ev.env, " (kører…)");
            toolCards[ev.id] = { ...card, name: ev.name, env: ev.env };
            timelineEl.appendChild(card.el);
            scrollBottom();
          } else if (evName === "approval_required") {
            showApprovalCard(timelineEl, ev);
          } else if (evName === "tool_result") {
            const durTxt = ev.duration_s != null ? ` (${fmtSec(ev.duration_s)})` : "";
            const label = `[${ev.env === "host" ? "Host" : "Sandkasse"}] Kørte ${ev.name}${durTxt}`;
            if (toolCards[ev.id]) {
              toolCards[ev.id].sum.textContent = label;
              toolCards[ev.id].pre.textContent = JSON.stringify(ev.result, null, 2);
            } else {
              timelineEl.appendChild(makeToolCard(ev.name, ev.result, ev.env, `${durTxt} → resultat`).el);
            }
            scrollBottom();
          } else if (evName === "outputs_created") {
            if (Array.isArray(ev.files) && ev.files.length) {
              timelineEl.appendChild(makeDownloadCards(ev.files, chatId));
              scrollBottom();
            }
          } else if (evName === "files_updated") {
            if (ev.sandbox) renderSandboxPane(ev.sandbox);
          } else if (evName === "error") {
            setBanner("");
            toast(`Fejl: ${ev.error}`, 6000);
          } else if (evName === "turn_done" || evName === "turn_aborted" || evName === "turn_error") {
            sawTerminal = true;
            if (mode==="sandbox" && ev.work) renderWork(ev.work);
            if (evName==="turn_done") {
              toast("Opgaven er afsluttet");
              if (document.hidden && window.Notification?.permission==="granted")
                new Notification("Muse Glimmer", {body:"Opgaven er afsluttet"});
            }
            if (evName === "turn_aborted") toast("Stoppet");
            if (evName === "turn_error") showFailure(timelineEl, ev.error);
            endTurnUI();
          }
        }
      }
      if (!sawTerminal && !background) {
        // Fallback cleanup if TCP stream closed abruptly without terminal event
        showFailure(timelineEl, "Forbindelsen blev afbrudt. Åbn samtalen igen for at se status.");
      }
    } catch (e) {
      toast(`Stream-fejl: ${e.message}`, 5000);
    } finally {
      endTurnUI();
      if (!sawTerminal && background && state.activeChatId === chatId) {
        try {
          await openChat(chatId);
        } catch {
          showFailure(timelineEl, "Kunne ikke hente status. Åbn samtalen igen, når forbindelsen er tilbage.");
        }
      }
      refreshStatus();
      if (state.activeChatId) refreshFiles();
      loadChats();
    }
  }

  async function refreshStatus() {
    try {
      const s = await api("/api/status");
      const srv = $("statServer");
      const sState = s.server_state || (s.server_running ? "running" : "offline");
      state.serverState = sState;
      const pwBtn = $("pauseWakeBtn");
      if (sState === "paused") {
        srv.className = "stat-item warn";
        srv.innerHTML = `<span class="dot"></span>Pauset (RAM fri)`;
        if (pwBtn) { pwBtn.textContent = "Væk model"; pwBtn.title = "Start modellen igen med samme profil og kontekst"; }
      } else if (sState === "sleeping") {
        srv.className = "stat-item warn";
        srv.innerHTML = `<span class="dot"></span>I dvale (RAM fri)`;
        if (pwBtn) { pwBtn.textContent = "Væk model"; pwBtn.title = "Væk modellen fra automatisk idle-dvale"; }
      } else if (sState === "running") {
        srv.className = "stat-item ok";
        srv.innerHTML = `<span class="dot"></span>Klar (${s.profile})`;
        if (pwBtn) { pwBtn.textContent = "Pause / Frigør RAM"; pwBtn.title = "Stopper modellen og frigør 10–11 GiB RAM med det samme"; }
      } else {
        srv.className = "stat-item err";
        srv.innerHTML = `<span class="dot"></span>Offline`;
        if (pwBtn) { pwBtn.textContent = "Start model"; pwBtn.title = "Start modellen"; }
      }
      state.profile = s.profile || "code";
      state.physicalCtx = s.ctx || 16384;
      if (s.safe_ctx_options) state.safeCtxOptions = s.safe_ctx_options;
      if (s.ctx_ram_est_mib) state.ctxRamEst = s.ctx_ram_est_mib;
      if (s.ctx_free_est_mib) state.ctxFreeEst = s.ctx_free_est_mib;
      if (s.sandbox_ttl) $("ttlSelect").value = s.sandbox_ttl;
      state.defaultWorkdir = s.default_workdir || state.defaultWorkdir;
      if (!$("workdirInput").value) $("workdirInput").value = state.defaultWorkdir;
      $("profileSelect").value = state.profile;
      if ($("ctxPopover").classList.contains("hidden")) renderSnapSlider(state.physicalCtx);
      $("qualitySelect").disabled = s.auto_verify_enabled === false;
      $("autoRunToggle").checked = !!s.sandbox_auto_run;
      $("backgroundToggle").disabled = !!s.sandbox_allow_network || !s.sandbox_auto_run;
      if ($("backgroundToggle").disabled) $("backgroundToggle").checked = false;
      if ($("autoSpecToggle")) $("autoSpecToggle").checked = s.auto_spec_enabled !== false;
      if ($("autoVerifyToggle")) $("autoVerifyToggle").checked = s.auto_verify_enabled !== false;
      $("netToggle").checked = !!s.sandbox_allow_network;
      $("settingsBtn").textContent = s.sandbox_allow_network ? "Netværk aktivt" : "Indstillinger";
      $("netAutoWrap").classList.toggle("hidden", !s.sandbox_allow_network);
      $("netAutoToggle").checked = !!s.sandbox_auto_approve_net_cmd;
      $("hostRoToggle").checked = !!s.host_auto_approve_ro;
      if (s.theme) document.documentElement.dataset.theme = s.theme;
      const t = s.telemetry || {};
      $("statGpu").textContent = t.gpu_total_used_mib != null ? `GPU: ${Math.round(t.gpu_total_used_mib)} MiB` : "GPU: N/A";
      $("statRam").textContent = t.mem_avail_mib != null ? `Fri RAM: ${(t.mem_avail_mib / 1024).toFixed(2)} GiB` : "Fri RAM: N/A";
      const sbBadge = document.querySelector("#sandboxControls .env-badge");
      if (sbBadge && s.sandbox_engine) {
        sbBadge.textContent = s.sandbox_engine === "docker"
          ? "Docker · 768 MiB"
          : "Bubblewrap · Python 3.12";
      }
    } catch (_) {}
  }

  // ===== Events =====
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest(".copy-code-btn");
    if (btn) {
      const txt = decodeURIComponent(escape(atob(btn.dataset.b64)));
      navigator.clipboard.writeText(txt).then(() => toast("Kode kopieret til udklipsholder"));
    }
    const texBtn = ev.target.closest(".copy-tex-btn");
    if (texBtn) {
      const txt = decodeURIComponent(escape(atob(texBtn.dataset.texB64)));
      navigator.clipboard.writeText(txt).then(() => toast("LaTeX-kilde kopieret"));
    }
    const pop = $("ctxPopover");
    if (!pop.classList.contains("hidden") && !ev.target.closest("#ctxPopover") && !ev.target.closest("#ctxIndicatorBtn")) {
      renderSnapSlider(state.physicalCtx);
      pop.classList.add("hidden");
    }
  });

  // Drag-and-drop onto chat pane
  let dragDepth = 0;
  $("mainPane").addEventListener("dragenter", (ev) => {
    if (ev.dataTransfer && Array.from(ev.dataTransfer.types || []).includes("Files")) {
      dragDepth++;
      $("dropOverlay").classList.remove("hidden");
    }
  });
  $("mainPane").addEventListener("dragover", (ev) => { ev.preventDefault(); });
  $("mainPane").addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) $("dropOverlay").classList.add("hidden");
  });
  $("mainPane").addEventListener("drop", async (ev) => {
    ev.preventDefault();
    dragDepth = 0;
    $("dropOverlay").classList.add("hidden");
    if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length) {
      await uploadFilesToSandbox(ev.dataTransfer.files);
    }
  });

  // Drag-and-drop onto right pane dropzone
  const dz = $("uploadDropzone");
  dz.addEventListener("click", () => $("sandboxFileInput").click());
  dz.addEventListener("dragover", (ev) => { ev.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", async (ev) => {
    ev.preventDefault();
    dz.classList.remove("dragover");
    if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length) {
      await uploadFilesToSandbox(ev.dataTransfer.files);
    }
  });

  $("paneUploadBtn").addEventListener("click", () => $("sandboxFileInput").click());
  $("composerUploadBtn").addEventListener("click", () => $("sandboxFileInput").click());
  $("sandboxFileInput").addEventListener("change", async (ev) => {
    await uploadFilesToSandbox(ev.target.files);
    ev.target.value = "";
  });
  $("imageNoteClose").addEventListener("click", () => $("imageNoteBanner").classList.add("hidden"));

  $("ttlSelect").addEventListener("change", async (ev) => {
    try {
      const res = await api("/api/sandbox/ttl", { method: "POST", body: JSON.stringify({ ttl: ev.target.value }) });
      toast(`Sandkasse-opbevaring sat til: ${ev.target.options[ev.target.selectedIndex].text}`);
      if (state.activeChatId) await refreshFiles();
    } catch (e) { toast(`Fejl: ${e.message}`, 4500); }
  });

  $("downloadAllZipBtn").addEventListener("click", () => {
    if (!state.activeChatId) { toast("Åbn en chat først"); return; }
    window.location.href = `/api/chats/${encodeURIComponent(state.activeChatId)}/sandbox/download-zip?scope=all`;
  });

  const doResetSandbox = async () => {
    if (!state.activeChatId) { toast("Ingen aktiv chat"); return; }
    if (!confirm("Nulstil denne chats sandkasse? Alle uploadede filer og outputs slettes.")) return;
    const res = await api(`/api/chats/${encodeURIComponent(state.activeChatId)}/sandbox/reset`, { method: "POST", body: "{}" });
    clearViewer();
    if (res.sandbox) renderSandboxPane(res.sandbox);
    toast("Sandkasse nulstillet — frisk /workspace oprettet");
  };
  $("resetSandboxBtn").addEventListener("click", doResetSandbox);
  $("paneResetBtn").addEventListener("click", doResetSandbox);

  $("ctxIndicatorBtn").addEventListener("click", () => { renderSnapSlider(state.physicalCtx); $("ctxPopover").classList.toggle("hidden"); });
  $("ctxPopoverClose").addEventListener("click", () => { renderSnapSlider(state.physicalCtx); $("ctxPopover").classList.add("hidden"); });
  $("ctxSnapSlider").addEventListener("input", (ev) => { renderSnapSlider(getSnapOptions()[Number(ev.target.value)] || state.physicalCtx); });
  $("ctxCancelBtn").addEventListener("click", () => renderSnapSlider(state.physicalCtx));
  $("ctxConfirmBtn").addEventListener("click", confirmPhysicalCtxReload);
  $("autoCompactToggle").addEventListener("change", saveContextPrefs);
  $("midStreamToggle").addEventListener("change", saveContextPrefs);
  $("compactThreshSelect").addEventListener("change", saveContextPrefs);
  $("keepTurnsInput").addEventListener("change", saveContextPrefs);
  $("compactNowBtn").addEventListener("click", () => triggerManualCompact($("compactFocusInput").value.trim()));

  $("sendBtn").addEventListener("click", sendMessage);
  $("stopBtn").addEventListener("click", async () => {
    await api("/api/chat/stop", { method: "POST", body: JSON.stringify({ chat_id: state.activeChatId || "", turn_id: state.activeTurnId || "" }) });
    toast("Stopper generering…");
  });
  $("promptInput").addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); sendMessage(); } });
  $("newChatBtn").addEventListener("click", () => createNewChat(document.querySelector(".mode-btn.active")?.dataset.mode || "sandbox"));
  $("searchInput").addEventListener("input", (ev) => { state.search = ev.target.value; loadChats(); });
  $("tabActive").addEventListener("click", () => { state.archivedView = false; $("tabActive").classList.add("active"); $("tabArchived").classList.remove("active"); loadChats(); });
  $("tabArchived").addEventListener("click", () => { state.archivedView = true; $("tabArchived").classList.add("active"); $("tabActive").classList.remove("active"); loadChats(); });
  const mobile = matchMedia("(max-width: 980px)");
  function fitSidebar() { $("sidebar").classList.toggle("collapsed", mobile.matches); }
  fitSidebar();
  mobile.addEventListener("change", fitSidebar);
  $("mainPane").addEventListener("pointerdown", ev => {
    if (mobile.matches && !ev.target.closest("#sidebarToggle")) $("sidebar").classList.add("collapsed");
  });
  function settings(open) {
    $("envStrip").hidden = !open;
    $("settingsBtn").setAttribute("aria-expanded", String(open));
  }
  $("settingsBtn").onclick = () => settings($("envStrip").hidden);
  document.addEventListener("keydown", e => {
    if (e.key === "Escape") {
      settings(false);
      if (mobile.matches) $("sidebar").classList.add("collapsed");
    }
  });
  $("sidebarToggle").addEventListener("click", () => $("sidebar").classList.toggle("collapsed"));
  $("filesToggle").addEventListener("click", () => { $("artifactPane").classList.toggle("hidden"); if (!$("artifactPane").classList.contains("hidden")) refreshFiles(); });
  $("closePaneBtn").addEventListener("click", () => $("artifactPane").classList.add("hidden"));
  $("refreshFilesBtn").addEventListener("click", refreshFiles);
  $("copyFileBtn").addEventListener("click", () => { if (state.lastFileContent) navigator.clipboard.writeText(state.lastFileContent).then(() => toast("Fil kopieret")); });
  $("downloadFileBtn").addEventListener("click", () => {
    if (state.activeChatId && state.lastFilePath) {
      window.location.href = `/api/chats/${encodeURIComponent(state.activeChatId)}/sandbox/file?path=${encodeURIComponent(state.lastFilePath)}&download=1`;
    }
  });
  $("chatTitleInput").addEventListener("change", async () => {
    if (state.activeChatId) {
      await api(`/api/chats/${state.activeChatId}`, { method: "PATCH", body: JSON.stringify({ title: $("chatTitleInput").value.trim() || "Ny chat" }) });
      loadChats();
    }
  });
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (state.streaming) return;
      const m = btn.dataset.mode;
      applyModeUI(m);
      if (state.activeChatId) await api(`/api/chats/${state.activeChatId}`, { method: "PATCH", body: JSON.stringify({ mode: m }) });
    });
  });
  $("effortSelect").addEventListener("change", async () => {
    if (state.activeChatId) await api(`/api/chats/${state.activeChatId}`, { method: "PATCH", body: JSON.stringify({ reasoning_effort: $("effortSelect").value }) });
  });
  $("saveWorkdirBtn").addEventListener("click", async () => {
    const wd = $("workdirInput").value.trim();
    if (state.activeChatId) await api(`/api/chats/${state.activeChatId}`, { method: "PATCH", body: JSON.stringify({ workdir: wd }) });
    state.defaultWorkdir = wd;
    toast(`Host-mappe sat til ${wd}`);
  });
  $("autoRunToggle").addEventListener("change", (ev) => api("/api/sandbox/settings", { method: "POST", body: JSON.stringify({ auto_run: ev.target.checked }) }));
  if ($("autoSpecToggle")) $("autoSpecToggle").addEventListener("change", (ev) => api("/api/sandbox/settings", { method: "POST", body: JSON.stringify({ auto_spec_enabled: ev.target.checked }) }));
  if ($("autoVerifyToggle")) $("autoVerifyToggle").addEventListener("change", (ev) => api("/api/sandbox/settings", { method: "POST", body: JSON.stringify({ auto_verify_enabled: ev.target.checked }) }));
  $("netToggle").addEventListener("change", async (ev) => {
    const allow = ev.target.checked;
    await api("/api/sandbox/settings", { method: "POST", body: JSON.stringify({ allow_network: allow }) });
    $("netAutoWrap").classList.toggle("hidden", !allow);
    toast(allow ? "Netværk AKTIVERET i sandkasse (stadig 100 % filsystem-isoleret)" : "Netværk slået FRA i sandkasse");
  });
  $("netAutoToggle").addEventListener("change", (ev) => api("/api/sandbox/settings", { method: "POST", body: JSON.stringify({ auto_approve_net_cmd: ev.target.checked }) }));
  $("hostRoToggle").addEventListener("change", (ev) => api("/api/sandbox/settings", { method: "POST", body: JSON.stringify({ auto_approve_host_ro: ev.target.checked }) }));
  $("themeToggle").addEventListener("click", async () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    await api("/api/sandbox/settings", { method: "POST", body: JSON.stringify({ theme: next }) });
  });
  $("pauseWakeBtn").addEventListener("click", async () => {
    const isDown = state.serverState === "paused" || state.serverState === "sleeping" || state.serverState === "offline";
    if (isDown) {
      setReloading(true, state.serverState === "sleeping" ? "Vækker model fra dvale…" : "Vækker model (~18 s)…");
      try {
        await api("/api/server/wake", { method: "POST", body: "{}" });
        toast("Model klar");
        await refreshStatus();
      } catch (e) { toast(`Kunne ikke vække model: ${e.message}`, 6000); }
      finally { setReloading(false); }
    } else {
      setReloading(true, "Frigør RAM…");
      try {
        await api("/api/server/pause", { method: "POST", body: "{}" });
        toast("Model pauset — RAM frigivet");
        await refreshStatus();
      } catch (e) { toast(`Pause fejlede: ${e.message}`, 6000); }
      finally { setReloading(false); }
    }
  });
  $("profileSelect").addEventListener("change", async (ev) => {
    const prof = ev.target.value;
    setReloading(true, `Skifter server-profil til ${prof}…`);
    try {
      await api("/api/server/profile", { method: "POST", body: JSON.stringify({ profile: prof, active_chat_id: state.activeChatId || "" }) });
      toast(`Profil skiftet til ${prof}`);
      await refreshStatus();
      if (state.activeChatId) await openChat(state.activeChatId);
    } catch (e) { toast(`Profilskift fejlede: ${e.message}`, 6000); refreshStatus(); }
    finally { setReloading(false); }
  });

  bindEmptyChips();
  refreshStatus();
  loadChats();
  setInterval(() => {
    if (!document.hidden) refreshStatus();
  }, 4000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshStatus();
  });
})();
