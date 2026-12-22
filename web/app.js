import {
  parseSidebar,
  toNetscapeHtml,
  toMarkdown,
  toSingleSpaceHtml,
  fuzzyMatch,
  addBookmarkToRaw,
  removeBookmarkFromRaw,
} from "./parser.js";

const STORAGE_KEYS = {
  gh: "arc_forever_gh_cfg",
};

const state = {
  mode: "demo",
  raw: null,
  parsed: null,
  selectedSpaceId: "ALL",
  query: "",
  includeUnpinned: false,
  dirty: false,
  ghSha: null,
};

const $ = (id) => document.getElementById(id);

function setStatus(text, kind = "") {
  const el = $("status-text");
  el.textContent = text;
  el.className = `status-pill ${kind}`.trim();
}

function downloadFile(filename, content, mime = "text/plain;charset=utf-8") {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function utf8ToBase64(str) {
  const bytes = new TextEncoder().encode(str);
  let binary = "";
  for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
  return btoa(binary);
}

export function base64ToUtf8(b64) {
  const binary = atob(String(b64).replace(/\s/g, ""));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return new TextDecoder("utf-8").decode(bytes);
}

function normalizeGithubPath(rawPath) {
  return String(rawPath || "")
    .trim()
    .replace(/^\/+|\/+$/g, "");
}

function encodeGithubPath(normalizedPath) {
  if (!normalizedPath) return "";
  return normalizedPath
    .split("/")
    .map((seg) => encodeURIComponent(seg))
    .join("/");
}

function isTooLargeError(errBody) {
  if (!errBody || typeof errBody !== "object") return false;
  if (
    Array.isArray(errBody.errors) &&
    errBody.errors.some((e) => e && e.code === "too_large")
  ) {
    return true;
  }
  const msg = String(errBody.message || "");
  return /too\s+large|1\s*mb/i.test(msg);
}

async function safeReadJson(res) {
  try {
    return await res.json();
  } catch {
    return null;
  }
}

async function fetchGithubBlobJson({ repo, sha, headers, fetchImpl }) {
  const blobUrl = `https://api.github.com/repos/${repo}/git/blobs/${encodeURIComponent(sha)}`;
  const blobRes = await fetchImpl(blobUrl, { headers });
  if (!blobRes.ok) {
    const errBody = await safeReadJson(blobRes);
    const detail = errBody?.message ? ` (${errBody.message})` : "";
    throw new Error(`GitHub Git Blobs API ${blobRes.status}${detail}`);
  }
  const blobData = await blobRes.json();
  if (blobData.encoding !== "base64" || typeof blobData.content !== "string") {
    throw new Error(`Unsupported Git Blob encoding: ${blobData.encoding || "unknown"}`);
  }
  return JSON.parse(base64ToUtf8(blobData.content));
}

export async function fetchGithubJsonFile(
  { repo, branch = "main", path = "StorableSidebar.json", token },
  fetchImpl = globalThis.fetch
) {
  const normalizedPath = normalizeGithubPath(path) || "StorableSidebar.json";
  const encodedPath = encodeGithubPath(normalizedPath);
  const headers = {
    Authorization: `Bearer ${token}`,
    Accept: "application/vnd.github+json",
  };
  const contentsUrl = `https://api.github.com/repos/${repo}/contents/${encodedPath}?ref=${encodeURIComponent(branch)}`;
  const res = await fetchImpl(contentsUrl, { headers });

  if (res.ok) {
    const data = await res.json();
    if (
      data &&
      data.encoding === "base64" &&
      typeof data.content === "string" &&
      data.content.trim().length > 0
    ) {
      return {
        raw: JSON.parse(base64ToUtf8(data.content)),
        sha: data.sha || null,
        via: "contents",
      };
    }
    if (data && data.sha) {
      const raw = await fetchGithubBlobJson({ repo, sha: data.sha, headers, fetchImpl });
      return {
        raw,
        sha: data.sha,
        via: "blob",
      };
    }
    throw new Error("GitHub Contents API returned empty content without blob SHA");
  }

  const errBody = await safeReadJson(res);
  if (res.status === 403 && isTooLargeError(errBody)) {
    const slashIdx = normalizedPath.lastIndexOf("/");
    const parentDir = slashIdx === -1 ? "" : normalizedPath.slice(0, slashIdx);
    const fileName = slashIdx === -1 ? normalizedPath : normalizedPath.slice(slashIdx + 1);
    const encodedParent = encodeGithubPath(parentDir);
    const dirUrl = `https://api.github.com/repos/${repo}/contents${encodedParent ? `/${encodedParent}` : ""}?ref=${encodeURIComponent(branch)}`;
    const dirRes = await fetchImpl(dirUrl, { headers });
    if (!dirRes.ok) {
      const dirErr = await safeReadJson(dirRes);
      const detail = dirErr?.message ? ` (${dirErr.message})` : "";
      throw new Error(`GitHub directory lookup failed: API ${dirRes.status}${detail}`);
    }
    const entries = await dirRes.json();
    if (!Array.isArray(entries)) {
      throw new Error("GitHub directory lookup did not return a file list");
    }
    const match =
      entries.find((e) => e && e.path === normalizedPath) ||
      entries.find((e) => e && e.name === fileName);
    if (!match || !match.sha) {
      throw new Error(`Unable to locate SHA for ${normalizedPath} in parent directory`);
    }
    const raw = await fetchGithubBlobJson({ repo, sha: match.sha, headers, fetchImpl });
    return {
      raw,
      sha: match.sha,
      via: "dir+blob",
    };
  }

  const detail = errBody?.message ? ` (${errBody.message})` : "";
  throw new Error(`GitHub API ${res.status}${detail}`);
}

export async function saveGithubJsonFile(
  { repo, branch = "main", path = "StorableSidebar.json", token, sha, raw },
  fetchImpl = globalThis.fetch
) {
  if (!sha) {
    throw new Error(
      "缺少远端文件 SHA，请先点击「拉取」同步最新版本后再提交 (Missing remote file SHA; please load from GitHub first)"
    );
  }
  const normalizedPath = normalizeGithubPath(path) || "StorableSidebar.json";
  const encodedPath = encodeGithubPath(normalizedPath);
  const url = `https://api.github.com/repos/${repo}/contents/${encodedPath}`;
  const body = {
    message: `web(arc-forever): update ${normalizedPath}`,
    branch,
    sha,
    content: utf8ToBase64(JSON.stringify(raw, null, 2) + "\n"),
  };
  const res = await fetchImpl(url, {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const errBody = await safeReadJson(res);
    if (res.status === 409) {
      throw new Error(
        "远端文件已更新导致 SHA 冲突（HTTP 409），请先重新「拉取」后再提交 (SHA conflict: remote file changed, please reload before saving)"
      );
    }
    const detail = errBody?.message ? ` (${errBody.message})` : "";
    throw new Error(`GitHub API ${res.status}${detail}`);
  }
  const data = await res.json();
  return { sha: data.content?.sha || sha };
}

function setSidebarData(raw, sourceLabel) {
  state.raw = raw;
  state.parsed = parseSidebar(raw);
  state.dirty = false;
  if (
    state.selectedSpaceId !== "ALL" &&
    !state.parsed.spaces.some((s) => s.id === state.selectedSpaceId)
  ) {
    state.selectedSpaceId = "ALL";
  }
  const s = state.parsed.stats;
  $("stats-text").textContent = `${s.spaces} Spaces · ${s.pinnedTabs} 固定标签 · ${s.folders} 文件夹 · ${s.topApps} Top Apps`;
  $("btn-download-raw").classList.toggle("hidden", state.mode !== "local");
  setStatus(`已加载：${sourceLabel}`, "ok");
  render();
}

function filterNodes(nodes, query) {
  if (!query) return nodes || [];
  const out = [];
  for (const node of nodes || []) {
    if (node.type === "tab" || node.type === "easel") {
      if (fuzzyMatch(query, `${node.title} ${node.url || ""}`)) out.push(node);
    } else if (node.type === "folder" || node.type === "splitView") {
      const folderHit = fuzzyMatch(query, node.title);
      const children = folderHit ? node.children : filterNodes(node.children, query);
      if (folderHit || children.length) {
        out.push({ ...node, children });
      }
    }
  }
  return out;
}

function renderTree(nodes) {
  const ul = document.createElement("ul");
  ul.className = "tree";
  for (const node of nodes || []) {
    if (node.type === "tab" || node.type === "easel") {
      const li = document.createElement("li");
      li.className = "tab-row";

      const main = document.createElement("div");
      main.className = "tab-main";

      const link = document.createElement("a");
      link.className = "tab-link";
      link.textContent = node.type === "easel" ? `🎨 ${node.title}` : node.title;
      if (node.url) {
        link.href = node.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      }
      main.appendChild(link);

      if (node.url) {
        const sub = document.createElement("span");
        sub.className = "tab-url";
        sub.textContent = node.url;
        main.appendChild(sub);
      }

      const del = document.createElement("button");
      del.className = "btn danger";
      del.title = "删除此书签";
      del.textContent = "删除";
      del.addEventListener("click", () => handleDeleteBookmark(node.id, node.title));

      li.append(main, del);
      ul.appendChild(li);
    } else if (node.type === "folder" || node.type === "splitView") {
      const li = document.createElement("li");
      const det = document.createElement("details");
      det.className = "folder-node";
      det.open = true;
      const sum = document.createElement("summary");
      const icon = node.type === "splitView" ? "◫" : node.icon || "📁";
      sum.textContent = `${icon} ${node.title} (${node.children.length})`;
      det.append(sum, renderTree(node.children));
      li.appendChild(det);
      ul.appendChild(li);
    }
  }
  return ul;
}

function render() {
  if (!state.parsed) return;

  // Top Apps
  const topEl = $("top-apps");
  topEl.innerHTML = "";
  const apps = filterNodes(state.parsed.topApps, state.query);
  if (!apps.length) {
    topEl.innerHTML = '<span class="hint" style="margin:0;">无 Top Apps</span>';
  } else {
    for (const app of apps) {
      const a = document.createElement("a");
      a.className = "top-app-chip";
      a.href = app.url || "#";
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      const host = (() => {
        try { return new URL(app.url).hostname.replace(/^www\./, ""); } catch { return ""; }
      })();
      const badge = document.createElement("strong");
      badge.textContent = (app.title || "?").slice(0, 2);
      const label = document.createElement("span");
      label.textContent = app.title || host;
      a.append(badge, label);
      a.title = `${app.title}\n${app.url}`;
      topEl.appendChild(a);
    }
  }

  // Space list & add-form select
  const listEl = $("space-list");
  const selectEl = $("add-space");
  listEl.innerHTML = "";
  selectEl.innerHTML = "";

  const allBtn = document.createElement("button");
  allBtn.className = `space-item ${state.selectedSpaceId === "ALL" ? "active" : ""}`;
  allBtn.innerHTML = `<span>全部 Spaces</span><span class="badge">${state.parsed.stats.pinnedTabs}</span>`;
  allBtn.addEventListener("click", () => {
    state.selectedSpaceId = "ALL";
    render();
  });
  listEl.appendChild(allBtn);

  for (const sp of state.parsed.spaces) {
    const btn = document.createElement("button");
    btn.className = `space-item ${state.selectedSpaceId === sp.id ? "active" : ""}`;
    const label = document.createElement("span");
    label.textContent = `${sp.icon ? sp.icon + " " : ""}${sp.title}`;
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = String(sp.stats.pinnedTabs);
    btn.append(label, badge);
    btn.addEventListener("click", () => {
      state.selectedSpaceId = sp.id;
      render();
    });
    listEl.appendChild(btn);

    const opt = document.createElement("option");
    opt.value = sp.id;
    opt.textContent = sp.title;
    if (sp.id === state.selectedSpaceId) opt.selected = true;
    selectEl.appendChild(opt);
  }

  // Main bookmark cards
  const content = $("content-area");
  content.innerHTML = "";
  const visibleSpaces =
    state.selectedSpaceId === "ALL"
      ? state.parsed.spaces
      : state.parsed.spaces.filter((s) => s.id === state.selectedSpaceId);

  for (const sp of visibleSpaces) {
    const pinned = filterNodes(sp.pinned, state.query);
    const unpinned = state.includeUnpinned ? filterNodes(sp.unpinned, state.query) : [];
    if (state.query && !pinned.length && !unpinned.length) continue;

    const card = document.createElement("article");
    card.className = "bookmark-card";
    const hdr = document.createElement("div");
    hdr.className = "space-header";
    const h2 = document.createElement("h2");
    h2.textContent = `${sp.icon ? sp.icon + " " : ""}${sp.title}`;
    const meta = document.createElement("span");
    meta.className = "badge";
    meta.textContent = `profile: ${sp.profile} · ${sp.stats.pinnedTabs} pinned`;
    hdr.append(h2, meta);
    card.appendChild(hdr);

    if (pinned.length) {
      card.appendChild(renderTree(pinned));
    } else {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = "此 Space 暂无匹配的固定书签。";
      card.appendChild(empty);
    }

    if (state.includeUnpinned && unpinned.length) {
      const subHdr = document.createElement("div");
      subHdr.className = "section-label";
      subHdr.style.marginTop = "14px";
      subHdr.textContent = "Today (Unpinned)";
      card.append(subHdr, renderTree(unpinned));
    }
    content.appendChild(card);
  }

  if (!content.children.length) {
    content.innerHTML = '<div class="bookmark-card"><p class="hint">没有匹配当前搜索条件的书签。</p></div>';
  }
}

function handleDeleteBookmark(itemId, title) {
  if (!state.raw) return;
  if (!confirm(`确定删除书签「${title}」吗？`)) return;
  try {
    state.raw = removeBookmarkFromRaw(state.raw, itemId);
    state.parsed = parseSidebar(state.raw);
    state.dirty = true;
    setStatus("已删除书签（未保存至远端/未下载）", "ok");
    render();
  } catch (err) {
    setStatus(`删除失败：${err.message}`, "err");
  }
}

async function loadDemo() {
  try {
    const res = await fetch("./demo-sidebar.json");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const raw = await res.json();
    setSidebarData(raw, "内置演示数据");
  } catch (err) {
    setStatus(`加载演示数据失败：${err.message}`, "err");
  }
}

// -------------------- Direct GitHub REST API Mode --------------------

function loadSavedConfigs() {
  try {
    const gh = JSON.parse(localStorage.getItem(STORAGE_KEYS.gh) || "{}");
    if (gh.repo) $("gh-repo").value = gh.repo;
    if (gh.branch) $("gh-branch").value = gh.branch;
    if (gh.path) $("gh-path").value = gh.path;
    if (gh.token) $("gh-token").value = gh.token;
  } catch { /* ignore */ }
}

function getGhConfig() {
  const cfg = {
    repo: $("gh-repo").value.trim(),
    branch: $("gh-branch").value.trim() || "main",
    path: $("gh-path").value.trim() || "StorableSidebar.json",
    token: $("gh-token").value.trim(),
  };
  localStorage.setItem(STORAGE_KEYS.gh, JSON.stringify(cfg));
  return cfg;
}

async function githubLoad() {
  const { repo, branch, path, token } = getGhConfig();
  if (!repo || !token) {
    setStatus("请填写 owner/repo 和 Fine-grained PAT", "err");
    return;
  }
  setStatus("正在从 GitHub 拉取...");
  try {
    const { raw, sha } = await fetchGithubJsonFile({ repo, branch, path, token });
    state.ghSha = sha;
    setSidebarData(raw, `GitHub ${repo}@${branch}`);
  } catch (err) {
    setStatus(`GitHub 拉取失败：${err.message}`, "err");
  }
}

async function githubSave() {
  const { repo, branch, path, token } = getGhConfig();
  if (!repo || !token || !state.raw) {
    setStatus("请先拉取或加载数据并填写 GitHub 凭据", "err");
    return;
  }
  if (!state.ghSha) {
    setStatus(
      "缺少远端文件 SHA，请先点击「拉取」同步最新版本后再提交 (Missing remote file SHA; please load first)",
      "err"
    );
    return;
  }
  setStatus("正在提交回 GitHub 私有仓库...");
  try {
    const { sha } = await saveGithubJsonFile({
      repo,
      branch,
      path,
      token,
      sha: state.ghSha,
      raw: state.raw,
    });
    state.ghSha = sha;
    state.dirty = false;
    setStatus(`已提交至 GitHub (${repo}@${branch})`, "ok");
  } catch (err) {
    setStatus(`GitHub 提交失败：${err.message}`, "err");
  }
}

// -------------------- Wiring UI Events --------------------

function switchMode(mode) {
  state.mode = mode;
  document.querySelectorAll(".mode-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  for (const m of ["demo", "local", "github"]) {
    $(`panel-${m}`).classList.toggle("hidden", m !== mode);
  }
  $("btn-download-raw").classList.toggle("hidden", mode !== "local" || !state.raw);
  if (mode === "demo" && !state.raw) loadDemo();
}

function handleLocalFile(file) {
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      const raw = JSON.parse(String(reader.result));
      setSidebarData(raw, `本地文件 ${file.name}`);
      $("btn-download-raw").classList.remove("hidden");
    } catch (err) {
      setStatus(`解析失败：${err.message}`, "err");
    }
  };
  reader.readAsText(file, "utf-8");
}

function init() {
  loadSavedConfigs();

  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchMode(btn.dataset.mode));
  });

  $("btn-reload-demo").addEventListener("click", loadDemo);

  const dz = $("dropzone");
  const fi = $("file-input");
  dz.addEventListener("click", () => fi.click());
  dz.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") fi.click();
  });
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    handleLocalFile(e.dataTransfer?.files?.[0]);
  });
  fi.addEventListener("change", () => handleLocalFile(fi.files?.[0]));

  $("btn-download-raw").addEventListener("click", () => {
    if (state.raw) downloadFile("StorableSidebar.json", JSON.stringify(state.raw, null, 2) + "\n", "application/json");
  });

  $("btn-gh-load").addEventListener("click", githubLoad);
  $("btn-gh-save").addEventListener("click", githubSave);
  $("btn-gh-clear").addEventListener("click", () => {
    localStorage.removeItem(STORAGE_KEYS.gh);
    $("gh-token").value = "";
    setStatus("已清除本地保存的 GitHub 凭据");
  });

  $("search-input").addEventListener("input", (e) => {
    state.query = e.target.value;
    render();
  });

  $("toggle-unpinned").addEventListener("change", (e) => {
    state.includeUnpinned = e.target.checked;
    render();
  });

  $("btn-toggle-add").addEventListener("click", () => {
    $("add-bookmark-form").classList.toggle("hidden");
  });

  $("add-bookmark-form").addEventListener("submit", (e) => {
    e.preventDefault();
    if (!state.raw) return;
    try {
      const title = $("add-title").value.trim();
      const url = $("add-url").value.trim();
      const spaceId = $("add-space").value;
      const res = addBookmarkToRaw(state.raw, spaceId, { title, url });
      state.raw = res.raw;
      state.parsed = parseSidebar(state.raw);
      state.dirty = true;
      $("add-title").value = "";
      $("add-url").value = "";
      $("add-bookmark-form").classList.add("hidden");
      setStatus(`已添加书签「${title}」（请点击保存或下载生效）`, "ok");
      render();
    } catch (err) {
      setStatus(`添加失败：${err.message}`, "err");
    }
  });

  $("btn-exp-netscape").addEventListener("click", () => {
    if (state.parsed) downloadFile("arc-bookmarks.html", toNetscapeHtml(state.parsed, state.includeUnpinned), "text/html;charset=utf-8");
  });
  $("btn-exp-md").addEventListener("click", () => {
    if (state.parsed) downloadFile("arc-bookmarks.md", toMarkdown(state.parsed, state.includeUnpinned), "text/markdown;charset=utf-8");
  });
  $("btn-exp-space").addEventListener("click", () => {
    if (!state.parsed) return;
    const spId = state.selectedSpaceId === "ALL" ? state.parsed.spaces[0]?.id : state.selectedSpaceId;
    const sp = state.parsed.spaces.find((s) => s.id === spId);
    const slug = (sp?.title || "space").toLowerCase().replace(/[^a-z0-9\u4e00-\u9fa5]+/g, "-");
    downloadFile(`arc-space-${slug}.html`, toSingleSpaceHtml(state.parsed, spId, state.includeUnpinned), "text/html;charset=utf-8");
  });

  loadDemo();
}

if (typeof document !== "undefined") {
  init();
}
