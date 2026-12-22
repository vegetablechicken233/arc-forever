import json
import re
import shutil
import struct
import subprocess
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from sync import sidebar_parser

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
FOR_AI_DIR = REPO_ROOT / "for-ai"


class TestWebAndForAI(unittest.TestCase):
    def test_web_static_assets_and_demo_json(self):
        for name in ("index.html", "styles.css", "parser.js", "app.js", "demo-sidebar.json", "llms.txt"):
            self.assertTrue((WEB_DIR / name).is_file(), f"Missing web/{name}")
        demo = sidebar_parser.load_and_parse(WEB_DIR / "demo-sidebar.json")
        self.assertGreaterEqual(demo["stats"]["spaces"], 2)
        self.assertGreaterEqual(demo["stats"]["pinnedTabs"], 5)

        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        for mode in ('data-mode="demo"', 'data-mode="local"', 'data-mode="github"'):
            self.assertIn(mode, html)
        self.assertNotIn('data-mode="server"', html)
        self.assertNotIn('id="panel-server"', html)

    def test_web_seo_and_social_assets(self):
        canonical_url = "https://vegetablechicken233.github.io/arc-forever/"
        og_image_url = "https://vegetablechicken233.github.io/arc-forever/og-image.png"

        # robots.txt
        robots_path = WEB_DIR / "robots.txt"
        self.assertTrue(robots_path.is_file(), "Missing web/robots.txt")
        robots = robots_path.read_text(encoding="utf-8")
        self.assertIn("Sitemap: https://vegetablechicken233.github.io/arc-forever/sitemap.xml", robots)
        for bot in ("ClaudeBot", "Claude-Web", "Claude-User", "Claude-SearchBot", "anthropic-ai"):
            self.assertIn(f"User-agent: {bot}", robots)

        # sitemap.xml
        sitemap_path = WEB_DIR / "sitemap.xml"
        self.assertTrue(sitemap_path.is_file(), "Missing web/sitemap.xml")
        root = ET.fromstring(sitemap_path.read_text(encoding="utf-8"))
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        locs = [el.text for el in root.findall("sm:url/sm:loc", ns)]
        self.assertIn(canonical_url, locs)
        self.assertIn(f"{canonical_url}llms.txt", locs)

        # index.html meta, canonical, OG, Twitter, and JSON-LD
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn(f'<link rel="canonical" href="{canonical_url}">', html)
        self.assertIn(f'property="og:image" content="{og_image_url}"', html)
        self.assertIn('name="twitter:card" content="summary_large_image"', html)
        self.assertIn(f'name="twitter:image" content="{og_image_url}"', html)

        ld_match = re.search(
            r'<script\s+type="application/ld\+json"\s*>(.*?)</script>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(ld_match, "Missing JSON-LD script block in web/index.html")
        ld_data = json.loads(ld_match.group(1))
        graph = ld_data.get("@graph", [ld_data])
        types = {node.get("@type") for node in graph if isinstance(node, dict)}
        self.assertIn("SoftwareApplication", types)
        self.assertIn("FAQPage", types)
        faq_node = next(node for node in graph if node.get("@type") == "FAQPage")
        self.assertGreaterEqual(len(faq_node.get("mainEntity", [])), 3)

        # og-image.png header, dimensions (1200x630), and size (<150 KB)
        og_path = WEB_DIR / "og-image.png"
        self.assertTrue(og_path.is_file(), "Missing web/og-image.png")
        og_bytes = og_path.read_bytes()
        self.assertTrue(og_bytes.startswith(b"\x89PNG\r\n\x1a\n"), "Invalid PNG signature")
        width, height = struct.unpack(">II", og_bytes[16:24])
        self.assertEqual((width, height), (1200, 630))
        self.assertLess(len(og_bytes), 150 * 1024, "og-image.png should be under 150 KB")

    def test_for_ai_templates_and_llms_sync(self):
        for name in ("SKILL.md", "PROMPT.md", "llms.txt"):
            self.assertTrue((FOR_AI_DIR / name).is_file(), f"Missing for-ai/{name}")

        skill_text = (FOR_AI_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_text.startswith("---\n"))
        self.assertIn("name: arc-forever", skill_text)
        self.assertIn("Case A", skill_text)
        self.assertIn("Case B", skill_text)
        self.assertIn("Case C", skill_text)

        self.assertEqual(
            (FOR_AI_DIR / "llms.txt").read_text(encoding="utf-8"),
            (WEB_DIR / "llms.txt").read_text(encoding="utf-8"),
            "web/llms.txt must stay in sync with for-ai/llms.txt",
        )

    def test_js_syntax_with_node(self):
        if not shutil.which("node"):
            self.skipTest("node not available")
        for js_file in (WEB_DIR / "parser.js", WEB_DIR / "app.js"):
            res = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"node --check failed on {js_file}: {res.stderr}")

    def test_web_parser_in_node(self):
        if not shutil.which("node"):
            self.skipTest("node not available")
        script = f"""
import fs from 'node:fs';
import assert from 'node:assert/strict';
import {{
  parseSidebar, toNetscapeHtml, toMarkdown, toSingleSpaceHtml,
  addBookmarkToRaw, removeBookmarkFromRaw, fuzzyMatch
}} from 'file://{WEB_DIR / "parser.js"}';

const raw = JSON.parse(fs.readFileSync('{WEB_DIR / "demo-sidebar.json"}', 'utf8'));
const parsed = parseSidebar(raw);
assert.equal(parsed.stats.spaces, 2);
assert.equal(parsed.stats.topApps, 3);
assert.ok(toNetscapeHtml(parsed).includes('<!DOCTYPE NETSCAPE-Bookmark-file-1>'));
assert.ok(toMarkdown(parsed).includes('# Arc Bookmarks'));
assert.ok(toSingleSpaceHtml(parsed, parsed.spaces[0].id).includes(parsed.spaces[0].title));
assert.equal(fuzzyMatch('py lib', 'Python 3 Standard Library'), true);
assert.equal(fuzzyMatch('zzz', 'Python 3 Standard Library'), false);

// Add & remove bookmark round-trip
const added = addBookmarkToRaw(raw, parsed.spaces[0].id, {{ title: 'Test Link', url: 'https://test.example.com' }});
const parsedAfterAdd = parseSidebar(added.raw);
assert.equal(parsedAfterAdd.stats.pinnedTabs, parsed.stats.pinnedTabs + 1);
const removedRaw = removeBookmarkFromRaw(added.raw, added.id);
assert.equal(parseSidebar(removedRaw).stats.pinnedTabs, parsed.stats.pinnedTabs);
console.log('NODE_WEB_OK');
"""
        res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node test failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}")
        self.assertIn("NODE_WEB_OK", res.stdout)

    def test_web_github_large_file_fallback_and_safety(self):
        if not shutil.which("node"):
            self.skipTest("node not available")

        app_src = (WEB_DIR / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("a.innerHTML", app_src, "Top Apps rendering must use safe DOM APIs")

        script = f"""
import assert from 'node:assert/strict';
import {{ fetchGithubJsonFile, saveGithubJsonFile, utf8ToBase64 }} from 'file://{WEB_DIR / "app.js"}';

const samplePayload = {{ version: 1, title: '测试中文🚀', spaces: [{{ id: 's1', name: '<Arc & Friends>' }}] }};
const sampleJson = JSON.stringify(samplePayload);
const sampleB64 = utf8ToBase64(sampleJson);
const chunkedB64 = sampleB64.slice(0, 10) + '\\n' + sampleB64.slice(10);

function makeRes(status, body) {{
  return {{
    ok: status >= 200 && status < 300,
    status,
    async json() {{ return body; }},
  }};
}}

// Case 1: <1 MB inline base64 via Contents API
{{
  const calls = [];
  const mockFetch = async (url, opts) => {{
    calls.push({{ url, opts }});
    assert.equal(url, 'https://api.github.com/repos/owner/priv/contents/StorableSidebar.json?ref=main');
    return makeRes(200, {{
      sha: 'sha-inline-001',
      encoding: 'base64',
      content: chunkedB64,
    }});
  }};
  const res = await fetchGithubJsonFile(
    {{ repo: 'owner/priv', branch: 'main', path: 'StorableSidebar.json', token: 'pat-1' }},
    mockFetch
  );
  assert.deepEqual(res.raw, samplePayload);
  assert.equal(res.sha, 'sha-inline-001');
  assert.equal(res.via, 'contents');
  assert.equal(calls.length, 1);
}}

// Case 2: 200 + encoding: "none" / empty content -> fallback to Git Blobs API
{{
  const calls = [];
  const mockFetch = async (url) => {{
    calls.push(url);
    if (url.includes('/contents/')) {{
      return makeRes(200, {{
        sha: 'sha-blob-002',
        encoding: 'none',
        content: '',
      }});
    }}
    if (url === 'https://api.github.com/repos/owner/priv/git/blobs/sha-blob-002') {{
      return makeRes(200, {{
        sha: 'sha-blob-002',
        encoding: 'base64',
        content: chunkedB64,
      }});
    }}
    throw new Error('Unexpected URL: ' + url);
  }};
  const res = await fetchGithubJsonFile(
    {{ repo: 'owner/priv', branch: 'main', path: 'StorableSidebar.json', token: 'pat-2' }},
    mockFetch
  );
  assert.deepEqual(res.raw, samplePayload);
  assert.equal(res.sha, 'sha-blob-002');
  assert.equal(res.via, 'blob');
  assert.equal(calls.length, 2);
}}

// Case 3a: 403 too_large for root file -> list root contents -> Git Blobs API
{{
  const calls = [];
  const mockFetch = async (url) => {{
    calls.push(url);
    if (url === 'https://api.github.com/repos/owner/priv/contents/StorableSidebar.json?ref=main') {{
      return makeRes(403, {{
        message: 'This API returns blobs up to 1 MB in size.',
        errors: [{{ resource: 'Blob', field: 'data', code: 'too_large' }}],
      }});
    }}
    if (url === 'https://api.github.com/repos/owner/priv/contents?ref=main') {{
      return makeRes(200, [
        {{ name: 'README.md', path: 'README.md', sha: 'other-sha' }},
        {{ name: 'StorableSidebar.json', path: 'StorableSidebar.json', sha: 'sha-large-root-003' }},
      ]);
    }}
    if (url === 'https://api.github.com/repos/owner/priv/git/blobs/sha-large-root-003') {{
      return makeRes(200, {{
        sha: 'sha-large-root-003',
        encoding: 'base64',
        content: sampleB64,
      }});
    }}
    throw new Error('Unexpected URL: ' + url);
  }};
  const res = await fetchGithubJsonFile(
    {{ repo: 'owner/priv', branch: 'main', path: 'StorableSidebar.json', token: 'pat-3' }},
    mockFetch
  );
  assert.deepEqual(res.raw, samplePayload);
  assert.equal(res.sha, 'sha-large-root-003');
  assert.equal(res.via, 'dir+blob');
  assert.equal(calls.length, 3);
}}

// Case 3b: 403 too_large for nested path -> list parent dir -> Git Blobs API
{{
  const calls = [];
  const mockFetch = async (url) => {{
    calls.push(url);
    if (url === 'https://api.github.com/repos/owner/priv/contents/arc/state/StorableSidebar.json?ref=sync') {{
      return makeRes(403, {{ message: 'File is too large for Contents API (> 1 MB)' }});
    }}
    if (url === 'https://api.github.com/repos/owner/priv/contents/arc/state?ref=sync') {{
      return makeRes(200, [
        {{ name: 'StorableSidebar.json', path: 'arc/state/StorableSidebar.json', sha: 'sha-large-nested-004' }},
      ]);
    }}
    if (url === 'https://api.github.com/repos/owner/priv/git/blobs/sha-large-nested-004') {{
      return makeRes(200, {{
        sha: 'sha-large-nested-004',
        encoding: 'base64',
        content: sampleB64,
      }});
    }}
    throw new Error('Unexpected URL: ' + url);
  }};
  const res = await fetchGithubJsonFile(
    {{ repo: 'owner/priv', branch: 'sync', path: '/arc/state/StorableSidebar.json', token: 'pat-4' }},
    mockFetch
  );
  assert.deepEqual(res.raw, samplePayload);
  assert.equal(res.sha, 'sha-large-nested-004');
  assert.equal(res.via, 'dir+blob');
  assert.equal(calls.length, 3);
}}

// Case 4: saveGithubJsonFile missing sha & HTTP 409 conflict
await assert.rejects(
  () => saveGithubJsonFile(
    {{ repo: 'owner/priv', branch: 'main', path: 'StorableSidebar.json', token: 'pat', sha: null, raw: samplePayload }},
    async () => {{ throw new Error('Should not fetch when sha missing'); }}
  ),
  /SHA/i
);

await assert.rejects(
  () => saveGithubJsonFile(
    {{ repo: 'owner/priv', branch: 'main', path: 'StorableSidebar.json', token: 'pat', sha: 'old-sha', raw: samplePayload }},
    async () => makeRes(409, {{ message: 'StorableSidebar.json does not match old-sha' }})
  ),
  /409|SHA/i
);

console.log('NODE_GH_FALLBACK_OK');
"""
        res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"Node GitHub test failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}")
        self.assertIn("NODE_GH_FALLBACK_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
