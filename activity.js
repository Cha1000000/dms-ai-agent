.pragma library

// Concise, single-line activity summaries for the floating indicator above the
// input card while an agent is thinking or calling tools.

function _clip(text, maxLen) {
    var limit = maxLen || 78;
    var s = String(text || "").replace(/\s+/g, " ").trim();
    if (!s) return "";
    if (s.length <= limit) return s;
    var cut = s.substring(0, limit - 1);
    var sp = cut.lastIndexOf(" ");
    if (sp > limit * 0.55) cut = cut.substring(0, sp);
    return cut.replace(/[,;:\-–—]+$/, "").trim() + "…";
}

function _stripInlineMd(text) {
    return String(text || "")
        .replace(/`([^`]+)`/g, "$1")
        .replace(/\*\*([^*]+)\*\*/g, "$1")
        .replace(/__([^_]+)__/g, "$1")
        .replace(/\*([^*]+)\*/g, "$1")
        .replace(/^#+\s*/, "")
        .replace(/^[-*•]\s+/, "")
        .replace(/^\d+\.\s+/, "")
        .replace(/\s+/g, " ")
        .trim();
}

function _isMeaningful(text) {
    var cleaned = String(text || "").replace(/[\s.,;:!?…\-–—_*`#()[\]]+/g, "");
    return cleaned.length >= 4;
}

// Extract the latest concise reasoning phrase from a streamed thinking buffer:
// 1) Prefer the newest markdown heading (e.g. **Checking layout** or ### Plan),
//    which Gemini/Antigravity and Claude emit as step titles.
// 2) Otherwise fall back to the newest clean sentence outside code fences.
function extractThoughtSummary(rawText, maxLen) {
    var raw = String(rawText || "");
    if (!raw.trim()) return "";

    // Drop fenced code blocks (including an unfinished fence at the tail).
    var withoutCode = raw.replace(/```[\s\S]*?(?:```|$)/g, "\n");
    var lines = withoutCode.split(/\r?\n/);

    // Pass 1: find the latest standalone bold or markdown heading line.
    var latestHeading = "";
    for (var i = 0; i < lines.length; i++) {
        var ln = lines[i].trim();
        if (!ln) continue;
        var mBold = ln.match(/^\*\*([^*]{4,120})\*\*:?$/);
        var mHash = ln.match(/^#{1,4}\s+(.{4,120})$/);
        var candidate = mBold ? mBold[1] : (mHash ? mHash[1] : "");
        if (candidate) {
            var cleanHead = _stripInlineMd(candidate).replace(/[:.]$/, "").trim();
            if (_isMeaningful(cleanHead)) latestHeading = cleanHead;
        }
    }
    if (latestHeading) return _clip(latestHeading, maxLen || 78);

    // Pass 2: walk backwards through lines to grab the newest meaningful sentence.
    for (var j = lines.length - 1; j >= 0; j--) {
        var plain = _stripInlineMd(lines[j]);
        if (!_isMeaningful(plain)) continue;
        // Take the first sentence of the current paragraph line if multiple exist.
        var sentMatch = plain.match(/^(.+?[.!?…])(?:\s|$)/);
        var chosen = (sentMatch && _isMeaningful(sentMatch[1])) ? sentMatch[1] : plain;
        return _clip(chosen, maxLen || 78);
    }
    return "";
}

function _basename(pathStr, homeDir) {
    var p = String(pathStr || "").trim();
    if (!p) return "";
    if (homeDir) p = p.split(homeDir).join("~");
    p = p.replace(/\/+$/, "");
    var idx = p.lastIndexOf("/");
    return idx >= 0 ? p.substring(idx + 1) : p;
}

function _firstLine(text) {
    return String(text || "").split(/\r?\n/)[0].replace(/\s+/g, " ").trim();
}

// Convert a canonical tool_use (name + input) into a short localized label.
function humanizeTool(name, input, tr, homeDir) {
    var rawName = String(name || "").trim();
    var inp = input || {};
    var lower = rawName.toLowerCase();
    var say = typeof tr === "function" ? tr : function(k, a) { return (a && a.target) ? a.target : k; };

    // ACP agents (e.g. agy) often pass an already human-readable title like
    // "Read DmsAgentSettings.qml" with empty input — keep it crisp as-is.
    if (rawName.indexOf(" ") >= 0 && Object.keys(inp).length === 0) {
        return _clip(rawName, 78);
    }

    // MCP prefixed tools: mcp__<server>__<tool>
    if (lower.indexOf("mcp__") === 0) {
        var parts = rawName.substring(5).split("__");
        var srv = parts[0] || "mcp";
        var fn = parts.slice(1).join("_");
        var target = fn ? (srv + ": " + fn) : srv;
        return _clip(say("activity.mcp", { target: target }), 78);
    }

    if (lower === "mcp_call_tool" || lower === "call_mcp_tool") {
        var sName = inp.server || inp.ServerName || "";
        var tName = inp.tool || inp.ToolName || "";
        var mcpTarget = sName && tName ? (sName + ": " + tName) : (tName || sName || "tool");
        return _clip(say("activity.mcp", { target: mcpTarget }), 78);
    }
    if (lower === "mcp_list_tools") {
        var lsTarget = inp.server || "tools";
        return _clip(say("activity.mcp", { target: lsTarget }), 78);
    }

    var fileTarget = _basename(inp.file_path || inp.path || inp.Path || "", homeDir);
    if (lower === "read" || lower === "read_file" || lower === "view_file" || lower === "read_resource") {
        return _clip(say("activity.read", { target: fileTarget || rawName }), 78);
    }
    if (lower === "edit" || lower === "write" || lower === "edit_file" || lower === "write_file" || lower === "multiedit" || lower === "notebookedit") {
        return _clip(say("activity.edit", { target: fileTarget || rawName }), 78);
    }
    if (lower === "bash" || lower === "run_command" || lower === "execute" || lower === "shell") {
        var cmd = _firstLine(inp.command || inp.CommandLine || inp.description || "");
        if (homeDir && cmd) cmd = cmd.split(homeDir).join("~");
        return _clip(say("activity.run", { target: cmd || rawName }), 78);
    }
    if (lower === "grep" || lower === "glob" || lower === "search_files" || lower === "find_files" || lower === "grep_search") {
        var q = _firstLine(inp.pattern || inp.query || inp.glob || fileTarget || "");
        return _clip(say("activity.search", { target: q || rawName }), 78);
    }
    if (lower === "list_dir" || lower === "ls" || lower === "list_directory") {
        return _clip(say("activity.list", { target: fileTarget || "." }), 78);
    }
    if (lower === "websearch" || lower === "webfetch" || lower === "search_web" || lower === "fetch_url") {
        var wq = _firstLine(inp.query || inp.url || "");
        return _clip(say("activity.web", { target: wq || rawName }), 78);
    }

    var genericArg = _firstLine(inp.command || inp.query || inp.pattern || inp.url || inp.description || fileTarget || "");
    var combined = genericArg ? (rawName + ": " + genericArg) : rawName;
    return _clip(say("activity.tool", { target: combined }), 78);
}

function formatElapsed(seconds, tr) {
    var sec = Math.floor(Number(seconds) || 0);
    if (sec < 1) return "";
    var say = typeof tr === "function" ? tr : function(k, a) {
        return k === "activity.minSec" ? (a.m + "m " + a.s + "s") : (a.s + "s");
    };
    if (sec < 60) return say("activity.sec", { s: sec });
    var mins = Math.floor(sec / 60);
    var rem = sec % 60;
    return say("activity.minSec", { m: mins, s: rem });
}
