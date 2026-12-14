"""Contract tests for activity.js (concise thought & tool status summaries for chat UI)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

ACTIVITY_JS = Path(__file__).resolve().parents[1] / "activity.js"


def run_js(snippet: str):
    src = ACTIVITY_JS.read_text(encoding="utf-8").replace(".pragma library", "")
    script = src + "\n" + snippet
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def test_extract_thought_prefers_latest_bold_or_markdown_heading():
    out = run_js(r"""
const t1 = "**Inspecting layout**\nLet me read DmsAgentChat.qml to see anchors.\n\n**Checking Liquid Glass blur**\nNeed to check glassPart().";
const t2 = "### Planning edits\nFirst edit i18n.js.\n### Verifying QML\nRunning qmllint.";
console.log(JSON.stringify({
    s1: extractThoughtSummary(t1, 80),
    s2: extractThoughtSummary(t2, 80),
}));
""")
    assert out["s1"] == "Checking Liquid Glass blur"
    assert out["s2"] == "Verifying QML"


def test_extract_thought_falls_back_to_clean_sentence_and_skips_code_blocks():
    out = run_js(r"""
const plain = "Проверяю список файлов в папке проекта.\n```bash\nls -la /tmp\n```\nСравниваю конфиги мессенджеров и ищу ошибку в подключении.";
const clipped = extractThoughtSummary("Это очень длинное рассуждение модели которое должно быть аккуратно обрезано до разумного лимита символов в одну строку без переполнения интерфейса", 60);
const tiny = extractThoughtSummary("  ...", 80);
console.log(JSON.stringify({ plain: extractThoughtSummary(plain, 80), clipped, tiny }));
""")
    assert "Сравниваю конфиги мессенджеров" in out["plain"]
    assert "ls -la" not in out["plain"]
    assert len(out["clipped"]) <= 60
    assert out["clipped"].endswith("…")
    assert out["tiny"] == ""


def test_humanize_tool_maps_builtin_mcp_and_acp_titles():
    out = run_js(r"""
const RU = {
    "activity.read": "Читаю {target}",
    "activity.edit": "Правлю {target}",
    "activity.run": "Выполняю: {target}",
    "activity.search": "Ищу: {target}",
    "activity.list": "Просматриваю {target}",
    "activity.web": "Ищу в сети: {target}",
    "activity.mcp": "MCP {target}",
    "activity.tool": "{target}"
};
function tr(key, args) {
    let s = RU[key] || key;
    if (args) {
        for (const k in args) s = s.replace("{" + k + "}", args[k]);
    }
    return s;
}
console.log(JSON.stringify({
    read: humanizeTool("read_file", { path: "/home/user/proj/DmsAgentChat.qml" }, tr, "/home/user"),
    edit: humanizeTool("Edit", { file_path: "/home/user/proj/i18n.js" }, tr, "/home/user"),
    bash: humanizeTool("Bash", { command: "git status --short\necho done" }, tr, "/home/user"),
    grep: humanizeTool("Grep", { pattern: "wakeDot" }, tr, "/home/user"),
    web: humanizeTool("search_web", { query: "PyMax WebClient qr" }, tr, "/home/user"),
    mcp: humanizeTool("mcp__obsidian-vault__search_notes", { query: "Jarvis" }, tr, "/home/user"),
    mcpCall: humanizeTool("mcp_call_tool", { server: "messengers", tool: "list_unread_chats" }, tr, "/home/user"),
    acpTitle: humanizeTool("Read DmsAgentSettings.qml", {}, tr, "/home/user"),
}));
""")
    assert out["read"] == "Читаю DmsAgentChat.qml"
    assert out["edit"] == "Правлю i18n.js"
    assert out["bash"] == "Выполняю: git status --short"
    assert out["grep"] == "Ищу: wakeDot"
    assert out["web"] == "Ищу в сети: PyMax WebClient qr"
    assert "obsidian-vault" in out["mcp"] and "search_notes" in out["mcp"]
    assert "messengers" in out["mcpCall"] and "list_unread_chats" in out["mcpCall"]
    assert out["acpTitle"] == "Read DmsAgentSettings.qml"


def test_format_elapsed_compact():
    out = run_js(r"""
const RU = { "activity.sec": "{s} с", "activity.minSec": "{m} м {s} с" };
function tr(k, a) {
    let s = RU[k] || k;
    for (const x in (a || {})) s = s.replace("{" + x + "}", a[x]);
    return s;
}
console.log(JSON.stringify({
    zero: formatElapsed(0, tr),
    sec: formatElapsed(7, tr),
    min: formatElapsed(75, tr),
}));
""")
    assert out["zero"] == ""
    assert out["sec"] == "7 с"
    assert out["min"] == "1 м 15 с"
