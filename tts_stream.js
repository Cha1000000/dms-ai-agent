.pragma library

// Incremental sentence extractor for streaming assistant responses into tts.py.
// Keeps track of open Markdown code fences so a sentence inside ```...``` is
// never split or spoken before the fence closes, and avoids repeating already
// spoken text when the final result event arrives.

function _hasOpenFence(text) {
    var lines = String(text || "").split("\n");
    var open = false;
    for (var i = 0; i < lines.length; i++) {
        if (/^\s*(?:```|~~~)/.test(lines[i])) {
            open = !open;
        }
    }
    return open;
}

function _normalize(text) {
    return String(text || "").replace(/\s+/g, " ").trim();
}

function createBuffer(minLen) {
    var threshold = minLen && minLen > 0 ? minLen : 25;
    var pending = "";
    var receivedAny = false;
    var flushed = false;

    function extractReady() {
        var ready = [];
        if (_hasOpenFence(pending)) return ready;

        // Split on sentence end (. ! ? …) followed by whitespace, or paragraph break.
        var re = /([.!?…]+(?:\s+)|\n\n+)/g;
        var lastCut = 0;
        var acc = "";
        var m;
        while ((m = re.exec(pending)) !== null) {
            var endIdx = m.index + m[0].length;
            var piece = pending.slice(lastCut, endIdx);
            // Avoid splitting inside a fenced block if the piece opens one.
            var candidate = acc + piece;
            if (_hasOpenFence(candidate)) {
                acc = candidate;
                lastCut = endIdx;
                continue;
            }
            if (_normalize(candidate).length >= threshold) {
                var clean = candidate.trim();
                if (clean.length > 0) ready.push(clean);
                acc = "";
            } else {
                acc = candidate;
            }
            lastCut = endIdx;
        }

        if (ready.length > 0) {
            pending = acc + pending.slice(lastCut);
        }
        return ready;
    }

    return {
        push: function (delta) {
            if (!delta || flushed) return [];
            var text = String(delta);
            if (!text) return [];
            receivedAny = true;
            pending = pending ? pending + (pending.slice(-1) === "\n" || text.charAt(0) === "\n" ? "" : "") + text : text;
            return extractReady();
        },
        flush: function (finalText) {
            if (flushed) return [];
            flushed = true;
            var out = [];
            if (receivedAny) {
                var tail = pending.trim();
                pending = "";
                if (tail.length > 0) out.push(tail);
            } else if (finalText) {
                var whole = String(finalText).trim();
                if (whole.length > 0) out.push(whole);
            }
            return out;
        }
    };
}
