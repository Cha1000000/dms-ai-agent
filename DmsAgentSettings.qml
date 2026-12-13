import QtQuick
import QtQuick.Layouts
import Quickshell.Io
import Quickshell
import Quickshell.Services.Pipewire
import qs.Common
import qs.Widgets
import qs.DCommon.Widgets
import qs.Modules.Plugins
import "providers.js" as Providers
import "i18n.js" as I18n

PluginSettings {
    id: root
    pluginId: "dmsAgent"

    // The interface language, the same rule the chat uses: the Language
    // setting is about speech recognition, but someone who fixes it to their
    // own language means the plugin to speak it too. Left on "auto" the
    // interface follows the locale. The page reads the setting itself: unlike
    // the chat it has no live property handed down by DmsAgent.qml.
    property string languageSetting: "auto"
    readonly property string uiLanguage: {
        var lang = (languageSetting && languageSetting !== "auto") ? languageSetting : "";
        if (!lang) {
            var env = Quickshell.env("LC_ALL") || Quickshell.env("LC_MESSAGES")
                        || Quickshell.env("LANG") || "";
            lang = String(env).substring(0, 2);
        }
        return String(lang).toLowerCase();
    }
    function reloadLanguage() {
        languageSetting = loadValue("voiceLanguage", "auto");
    }
    // PluginSettings already defines Component.onCompleted and
    // onPluginServiceChanged (variants, child reloads); redefining either here
    // would override them. A 0 ms timer and a change of our own flag do the
    // post-init read instead.
    property int dataRevision: 0
    property bool serviceReady: pluginService !== null
    property bool _reloadingSettings: false

    // PluginSettings.onPluginServiceChanged only calls loadValue() on direct
    // content[] children, missing every setting nested inside our card Columns.
    // Without a recursive pass, ToggleSetting/StringSetting stay uninitialized
    // (dropping clicks) and SelectionSetting keeps defaultValue after reopen.
    function reloadNestedSettings(item) {
        if (!item || !item.children)
            return;
        for (let i = 0; i < item.children.length; i++) {
            const child = item.children[i];
            if (!child)
                continue;
            if (typeof child.loadValue === "function")
                child.loadValue();
            reloadNestedSettings(child);
        }
    }

    function reloadAllSettings() {
        if (!serviceReady || _reloadingSettings)
            return;
        _reloadingSettings = true;
        try {
            reloadLanguage();
            reloadNestedSettings(root);
            // Reconcile per-provider permission mode after both providerSelect
            // and permissionSelect have loaded (default is always "auto").
            if (providerSelect && permissionSelect) {
                const map = root.loadValue("permissionModes", {}) || {};
                const pid = providerSelect.value || "claude";
                const want = !providerCanAskFirst ? "auto"
                        : (map[pid] !== undefined ? map[pid] : root.loadValue("permissionMode", "auto"));
                if (permissionSelect.value !== want)
                    permissionSelect.value = want;
            }
            dataRevision++;
        } finally {
            _reloadingSettings = false;
        }
    }

    onServiceReadyChanged: {
        dataRevision++;
        if (serviceReady)
            Qt.callLater(reloadAllSettings);
    }
    Timer {
        interval: 0
        running: true
        onTriggered: {
            if (root.serviceReady)
                root.reloadAllSettings();
            else
                root.dataRevision++;
        }
    }
    Connections {
        target: root.pluginService
        enabled: root.pluginService !== null
        function onPluginDataChanged(changedPluginId) {
            if (changedPluginId !== root.pluginId || root._reloadingSettings)
                return;
            root.dataRevision++;
            root.reloadLanguage();
            // The chat also changes claudeModel on its own: restoring the
            // provider's saved model, or replacing a foreign id with one from
            // the provider's catalog. Follow it, unless the field is focused.
            if (modelSetting)
                Qt.callLater(modelSetting.loadValue);
        }
    }

    // Microphones offered in the dropdown. Sinks are outputs and streams are
    // individual apps, so both are filtered out; what is left are capture devices.
    // The label is what the audio settings show, the stored value is the node
    // name, which is what pw-record takes as --target.
    readonly property var micNodes: Pipewire.nodes.values.filter(n => n && n.audio && !n.isSink && !n.isStream)

    readonly property var micOptions: {
        const list = [{ label: I18n.t(root.uiLanguage, "settings.mic.default"), value: "" }];
        for (const node of micNodes)
            list.push({ label: micLabel(node), value: node.name });
        return list;
    }

    // Agent CLIs the chat can run. Providers.js is the registry; adding one there
    // is enough for it to show up here and in the model picker.
    property var externalProviders: ({})
    // SelectionSetting resolves its stored value against the options it has at
    // that moment. Registry providers arrive later (registry.py is a Process),
    // so a saved "opencode-acp" fell back to the default label and the "in use"
    // badge had nothing to match. Re-read once the list is complete.
    onExternalProvidersChanged: Qt.callLater(function() { providerSelect.loadValue(); })
    readonly property var providerOptions: {
        const list = [];
        for (const p of Providers.all())
            list.push({ label: p.title, value: p.id });
        for (const id of Object.keys(externalProviders)) {
            const p = externalProviders[id];
            if (p && ["acp", "codex", "claude-cli", "openai"].indexOf(p.adapter) >= 0)
                list.push({ label: p.title || id, value: id });
        }
        return list;
    }

    // Ask-first needs the can_use_tool handshake; Qoder and CVC do not speak it,
    // so those providers only offer "No confirmation".
    readonly property bool providerCanAskFirst: {
        const p = Providers.byId(providerSelect.value || "claude");
        return !!(p && p.caps && p.caps.askFirst);
    }
    readonly property var permissionModeOptions: {
        if (providerCanAskFirst)
            return [
                { label: I18n.t(root.uiLanguage, "settings.permissions.ask"), value: "confirm" },
                { label: I18n.t(root.uiLanguage, "settings.permissions.auto"), value: "auto" }
            ];
        return [{ label: I18n.t(root.uiLanguage, "settings.permissions.autoOnly"), value: "auto" }];
    }
    readonly property string permissionModeDesc: {
        return I18n.t(root.uiLanguage, providerCanAskFirst
                      ? "settings.permissions.descAsk" : "settings.permissions.descAuto");
    }

    // The mode is kept per provider. Forcing "auto" into the single stored key
    // whenever a provider without the handshake was selected silently
    // downgraded the user's Ask-first preference for Claude Code after a visit
    // to Qoder, and nothing ever restored it.
    Connections {
        target: providerSelect
        function onValueChanged() {
            if (!root.serviceReady || root._reloadingSettings)
                return;
            const map = root.loadValue("permissionModes", {}) || {};
            const canAsk = providerCanAskFirst;
            const want = !canAsk ? "auto"
                    : (map[providerSelect.value] !== undefined ? map[providerSelect.value] : "auto");
            if (permissionSelect.value !== want)
                permissionSelect.value = want;
            // The model is per provider too, and StringSetting reads its value
            // once at creation: without this the field kept the previous
            // provider's id while the chat already used the restored one.
            Qt.callLater(modelSetting.loadValue);
        }
    }

    // Keep the per-provider permission map synced when edited in Settings,
    // even if no chat panel instance has processed the change yet.
    Connections {
        target: permissionSelect
        function onValueChanged() {
            if (!root.serviceReady || root._reloadingSettings)
                return;
            const pid = providerSelect.value || "claude";
            const raw = root.loadValue("permissionModes", {}) || {};
            if (raw[pid] === permissionSelect.value)
                return;
            const next = Object.assign({}, raw);
            next[pid] = permissionSelect.value;
            root.saveValue("permissionModes", next);
        }
    }

    function micLabel(node) {
        const props = node.properties || {};
        return props["node.description"] || node.description || node.nickname || node.name;
    }

    function _clampInt(raw, fallback, lo, hi) {
        if (raw === undefined || raw === null || raw === "")
            return fallback;
        const n = Math.round(Number(raw));
        return isNaN(n) ? fallback : Math.max(lo, Math.min(hi, n));
    }

    // Integer slider modeled after InterAss NumberSetting: saves on release
    // instead of every drag pixel (each write rewrites plugin_settings.json and
    // triggers onPluginDataChanged in every bar instance), avoids spurious saves
    // on settings open, and stays synced with external changes (e.g. Ctrl+wheel).
    component NumberSetting: Column {
        id: num

        required property string settingKey
        required property string label
        property string description: ""
        property int defaultValue: 0
        property int minimum: 0
        property int maximum: 100
        property string unit: ""

        readonly property int storedValue: {
            root.serviceReady;
            root.dataRevision;
            return root._clampInt(root.loadValue(settingKey, defaultValue), defaultValue, minimum, maximum);
        }

        width: parent.width
        spacing: Theme.spacingS

        StyledText {
            text: num.label
            font.pixelSize: Theme.fontSizeMedium
            font.weight: Theme.fontWeightMedium
            color: Theme.surfaceText
        }

        StyledText {
            text: num.description
            font.pixelSize: Theme.fontSizeSmall
            color: Theme.surfaceVariantText
            width: parent.width
            wrapMode: Text.WordWrap
            visible: num.description !== ""
        }

        DSlider {
            id: slider
            upDownKeysStep: false
            width: parent.width
            minimum: num.minimum
            maximum: num.maximum
            unit: num.unit
            wheelEnabled: false
            thumbOutlineColor: Theme.withAlpha(Theme.surfaceContainerHighest, Theme.popupTransparency)

            // Capture value from sliderValueChanged: isDragging is cleared at the
            // end of release and the Binding below restores slider.value right away.
            property int picked: num.storedValue
            onIsDraggingChanged: {
                if (isDragging)
                    picked = value;
            }
            onSliderValueChanged: v => picked = v
            onSliderDragFinished: finalValue => {
                const v = root._clampInt(finalValue, picked, num.minimum, num.maximum);
                picked = v;
                if (v !== num.storedValue)
                    root.saveValue(num.settingKey, v);
            }
            Connections {
                target: num
                function onStoredValueChanged() {
                    if (!slider.isDragging)
                        slider.picked = num.storedValue;
                }
            }
        }

        Binding {
            target: slider
            property: "value"
            value: num.storedValue
            when: !slider.isDragging
            restoreMode: Binding.RestoreNone
        }
    }

    // SelectionSetting reads synchronously too and shows its default after reopening.
    component SavedSelection: SelectionSetting {
        Component.onCompleted: Qt.callLater(loadValue)
    }

    // The CheapVibeCode API key. Lives in ~/.local/state/dms-agent/providers.json
    // (0600) via provider_secrets.py — not in plugin settings, which ccsync
    // copies between machines. "Test" hits GET /v1/models with the stored key.
    component CvcKeySetting: Column {
        id: cvcKey
        width: parent.width
        spacing: Theme.spacingS

        readonly property string secretsScript: decodeURIComponent(String(Qt.resolvedUrl("provider_secrets.py")).replace(/^file:\/\//, ""))
        property string keyStatus: ""

        function loadStatus() {
            keyCheck.running = true;
        }
        Component.onCompleted: Qt.callLater(loadStatus)

        Process {
            id: keyCheck
            command: ["python3", cvcKey.secretsScript, "check", "cvc"]
            stdout: StdioCollector {
                onStreamFinished: cvcKey.keyStatus = String(text).trim()
            }
        }
        Process {
            id: keySave
            // The key goes in through stdin, never as an argument: a command
            // line is readable by any user of the machine in /proc/<pid>/cmdline.
            property string pendingKey: ""
            command: ["python3", cvcKey.secretsScript, "set", "cvc"]
            stdinEnabled: true
            onStarted: {
                write(pendingKey + "\n");
                stdinEnabled = false;
                pendingKey = "";
            }
            stdout: StdioCollector {
                onStreamFinished: {
                    cvcKey.keyResult = String(text).trim() === "ok"
                            ? I18n.t(root.uiLanguage, "settings.cvc.saved")
                            : I18n.t(root.uiLanguage, "settings.cvc.saveFailed");
                    cvcKey.loadStatus();
                }
            }
        }
        Process {
            id: keyTest
            command: ["python3", cvcKey.secretsScript, "test", "cvc"]
            stdout: StdioCollector {
                onStreamFinished: {
                    const out = String(text).trim();
                    if (out.indexOf("ok ") === 0)
                        cvcKey.keyResult = I18n.t(root.uiLanguage, "settings.cvc.works",
                                                  { n: out.substring(3) });
                    else if (out === "missing")
                        cvcKey.keyResult = I18n.t(root.uiLanguage, "settings.cvc.missing");
                    else
                        cvcKey.keyResult = out;
                }
            }
        }
        property string keyResult: ""

        StyledText {
            text: I18n.t(root.uiLanguage, "settings.cvc.title")
            font.pixelSize: Theme.fontSizeMedium
            font.weight: Font.Medium
            color: Theme.surfaceText
        }
        StyledText {
            text: I18n.t(root.uiLanguage, "settings.cvc.desc")
            font.pixelSize: Theme.fontSizeSmall
            color: Theme.surfaceVariantText
            width: parent.width
            wrapMode: Text.WordWrap
        }

        Row {
            width: parent.width
            spacing: Theme.spacingM

            DankTextField {
                id: keyField
                width: parent.width - saveBtn.width - testBtn.width - Theme.spacingM * 2
                placeholderText: cvcKey.keyStatus === "set"
                                 ? I18n.t(root.uiLanguage, "settings.cvc.savedPlaceholder")
                                 : I18n.t(root.uiLanguage, "settings.cvc.placeholder")
                showPasswordToggle: true
                echoMode: TextInput.Password
            }
            DankButton {
                id: saveBtn
                text: I18n.t(root.uiLanguage, "settings.cvc.save")
                onClicked: {
                    if (keyField.text.trim() === "") return;
                    keySave.pendingKey = keyField.text.trim();
                    keyField.text = "";
                    keySave.running = true;
                }
            }
            DankButton {
                id: testBtn
                text: I18n.t(root.uiLanguage, "settings.cvc.test")
                onClicked: {
                    cvcKey.keyResult = I18n.t(root.uiLanguage, "settings.cvc.checking");
                    // models.py --provider cvc refreshes the cache and fails when
                    // the key is missing or rejected; that is the validation.
                    keyTest.running = true;
                }
            }
        }
        StyledText {
            text: cvcKey.keyResult
            font.pixelSize: Theme.fontSizeSmall
            color: Theme.surfaceVariantText
            visible: cvcKey.keyResult !== ""
        }
    }

    // --- External provider registry (providers.json) ---
    // The form writes through registry.py; the JSON editor edits the same
    // entries. Keys are never shown here: they live in the registry's "keys"
    // section, managed via provider_secrets.py (the CvcKeySetting pattern).
    readonly property string registryScript: decodeURIComponent(String(Qt.resolvedUrl("registry.py")).replace(/^file:\/\//, ""))
    readonly property string ttsScript: decodeURIComponent(String(Qt.resolvedUrl("tts.py")).replace(/^file:\/\//, ""))
    readonly property string wakeScript: decodeURIComponent(String(Qt.resolvedUrl("wake.py")).replace(/^file:\/\//, ""))
    readonly property string wakeChimeAsset: decodeURIComponent(String(Qt.resolvedUrl("assets/chime.wav")).replace(/^file:\/\//, ""))
    readonly property string mcpClientScript: decodeURIComponent(String(Qt.resolvedUrl("mcp_client.py")).replace(/^file:\/\//, ""))
    readonly property string mcpConfigPath: (Quickshell.env("XDG_STATE_HOME") || (Quickshell.env("HOME") + "/.local/state")) + "/dms-agent/mcp.json"
    readonly property string memoryScript: decodeURIComponent(String(Qt.resolvedUrl("memory_store.py")).replace(/^file:\/\//, ""))
    readonly property string openScript: decodeURIComponent(String(Qt.resolvedUrl("openfile.py")).replace(/^file:\/\//, ""))
    readonly property string memoryPath: (Quickshell.env("XDG_STATE_HOME") || (Quickshell.env("HOME") + "/.local/state")) + "/dms-agent/MEMORY.md"
    property var wakeStatusInfo: null
    property bool vramFreeBusy: false
    property string vramFreeStatus: ""
    property var mcpServersList: []
    property string mcpLoadError: ""
    property var memoryStatusInfo: null

    // Local Piper models discovered via `tts.py voices`.
    property var piperVoiceIds: ["ru_RU-ruslan-medium", "ru_RU-dmitri-medium", "ru_RU-denis-medium"]
    property bool ttsTestPlaying: false
    property string ttsTestStatus: ""

    readonly property var piperVoiceOptions: {
        const list = [];
        for (const id of piperVoiceIds)
            list.push({ label: id, value: id });
        return list;
    }

    readonly property var sileroVoiceOptions: [
        { label: "eugene (RU, мужской, 48 кГц)", value: "eugene" },
        { label: "xenia (RU, женский, 48 кГц)", value: "xenia" },
        { label: "aidar (RU, мужской, 48 кГц)", value: "aidar" },
        { label: "baya (RU, женский, 48 кГц)", value: "baya" },
        { label: "kseniya (RU, женский, 48 кГц)", value: "kseniya" }
    ]

    readonly property var edgeVoiceOptions: [
        { label: "ru-RU-DmitryNeural (RU, male)", value: "ru-RU-DmitryNeural" },
        { label: "ru-RU-SvetlanaNeural (RU, female)", value: "ru-RU-SvetlanaNeural" },
        { label: "en-US-AndrewNeural (EN, male)", value: "en-US-AndrewNeural" },
        { label: "en-US-JennyNeural (EN, female)", value: "en-US-JennyNeural" }
    ]

    Process {
        id: voicesListProc
        command: ["python3", root.ttsScript, "voices"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const data = JSON.parse(String(text).trim());
                    if (data && Array.isArray(data.piper) && data.piper.length > 0) {
                        root.piperVoiceIds = data.piper;
                        if (piperVoiceSelect) Qt.callLater(piperVoiceSelect.loadValue);
                    }
                } catch (e) {}
            }
        }
    }

    Process {
        id: ttsTestProc
        property string backendVal: "silero"
        property string voiceVal: "eugene"
        property string fallbackVal: "eugene"
        property string fallbackPiperVal: "ru_RU-ruslan-medium"
        property string speedVal: "1.00"
        property string langVal: "ru"
        property string phraseVal: ""
        property string venvVal: ""
        stdinEnabled: true
        command: {
            var env = (venvVal ? ("DMS_AGENT_SPEECH_VENV=" + root._shq(venvVal) + " ") : "")
                + "DMS_AGENT_TTS_FALLBACK_PIPER=" + root._shq(fallbackPiperVal) + " ";
            var cmd = env + "python3 " + root._shq(root.ttsScript) + " speak"
                + " --backend " + root._shq(backendVal)
                + " --voice " + root._shq(voiceVal)
                + " --fallback-voice " + root._shq(fallbackVal)
                + " --speed " + root._shq(speedVal)
                + " --lang " + root._shq(langVal)
                + " --wait -";
            return ["bash", "-lc", cmd];
        }
        onStarted: {
            write(phraseVal);
            stdinEnabled = false;
        }
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const res = JSON.parse(String(text).trim());
                    if (!res.ok && res.error) root.ttsTestStatus = String(res.error);
                } catch (e) {}
            }
        }
        stderr: StdioCollector {}
        onExited: {
            root.ttsTestPlaying = false;
            if (root.ttsTestStatus === I18n.t(root.uiLanguage, "settings.ttsTest.playing"))
                root.ttsTestStatus = "";
        }
    }

    Process {
        id: ttsTestStopProc
        command: ["python3", root.ttsScript, "stop"]
    }

    Process {
        id: wakeStatusProc
        property string venvVal: ""
        command: {
            var cmd = ["python3", root.wakeScript, "status"];
            if (venvVal && venvVal.trim() !== "")
                cmd.push("--venv", venvVal.trim());
            return cmd;
        }
        running: true
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    root.wakeStatusInfo = JSON.parse(String(text).trim());
                } catch (e) {
                    root.wakeStatusInfo = null;
                }
            }
        }
    }

    Process {
        id: wakeChimeTestProc
        command: ["pw-play", root.wakeChimeAsset]
    }

    function refreshWakeStatus() {
        wakeStatusProc.venvVal = String(root.loadValue("speechVenv", "") || "").trim();
        wakeStatusProc.running = false;
        wakeStatusProc.running = true;
    }

    Process {
        id: freeVramProc
        command: ["python3", root.mcpClientScript, "free-vram"]
        stdout: StdioCollector {
            onStreamFinished: {
                root.vramFreeBusy = false;
                try {
                    const res = JSON.parse(String(text).trim());
                    const stopped = Array.isArray(res.stopped_models) ? res.stopped_models : [];
                    if (!res.ok) {
                        root.vramFreeStatus = I18n.t(root.uiLanguage, "settings.ollama.vram.failed");
                    } else if (stopped.length > 0) {
                        root.vramFreeStatus = I18n.t(root.uiLanguage, "settings.ollama.vram.done", { models: stopped.join(", ") });
                    } else {
                        root.vramFreeStatus = I18n.t(root.uiLanguage, "settings.ollama.vram.none");
                    }
                } catch (e) {
                    root.vramFreeStatus = I18n.t(root.uiLanguage, "settings.ollama.vram.failed");
                }
            }
        }
        stderr: StdioCollector {}
        onExited: root.vramFreeBusy = false
    }

    function runFreeVram() {
        if (vramFreeBusy) return;
        vramFreeBusy = true;
        vramFreeStatus = I18n.t(root.uiLanguage, "settings.ollama.vram.busy");
        freeVramProc.running = true;
    }

    FileView {
        path: root.mcpConfigPath
        watchChanges: true
        onFileChanged: root.reloadMcpServers()
    }

    Process {
        id: mcpListProc
        command: ["python3", root.mcpClientScript, "list"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const res = JSON.parse(String(text).trim());
                    root.mcpServersList = Array.isArray(res.servers) ? res.servers : [];
                    root.mcpLoadError = res.error ? String(res.error) : "";
                } catch (e) {
                    root.mcpServersList = [];
                    root.mcpLoadError = String(e);
                }
            }
        }
    }

    Process {
        id: mcpToggleProc
        property string targetId: ""
        property bool targetEnabled: true
        command: ["python3", root.mcpClientScript, "toggle", targetId, targetEnabled ? "1" : "0"]
        onExited: root.reloadMcpServers()
    }

    function reloadMcpServers() {
        if (mcpListProc.running) return;
        mcpListProc.running = true;
    }

    function toggleMcpServer(serverId, enabled) {
        if (mcpToggleProc.running) return;
        mcpToggleProc.targetId = String(serverId);
        mcpToggleProc.targetEnabled = !!enabled;
        mcpToggleProc.running = true;
    }

    FileView {
        path: root.memoryPath
        watchChanges: true
        onFileChanged: root.reloadMemoryStatus()
    }

    Process {
        id: memoryStatusProc
        command: ["python3", root.memoryScript, "status"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: {
                try { root.memoryStatusInfo = JSON.parse(String(text).trim()); }
                catch (e) { root.memoryStatusInfo = null; }
            }
        }
    }

    Process {
        id: openMemoryProc
        command: ["bash", "-lc", "mkdir -p \"$(dirname " + root._shq(root.memoryPath) + ")\"; [ -f " + root._shq(root.memoryPath) + " ] || (umask 077 && printf '# Local Memory (shared across Jarvis providers)\\n\\n' > " + root._shq(root.memoryPath) + "); python3 " + root._shq(root.openScript) + " " + root._shq(root.memoryPath)]
        onExited: root.reloadMemoryStatus()
    }

    function reloadMemoryStatus() {
        if (memoryStatusProc.running) return;
        memoryStatusProc.running = true;
    }

    function _shq(s) {
        return "'" + String(s).replace(/'/g, "'\"'\"'") + "'";
    }

    function runTtsTest() {
        if (ttsTestPlaying) {
            ttsTestStopProc.running = true;
            ttsTestPlaying = false;
            ttsTestStatus = "";
            return;
        }
        const backend = ttsBackendSelect ? ttsBackendSelect.value : "silero";
        if (backend === "off") return;
        const speedPct = root._clampInt(root.loadValue("ttsSpeedPercent", 100), 100, 75, 150);
        ttsTestProc.backendVal = backend;
        ttsTestProc.voiceVal = backend === "edge"
            ? (edgeVoiceSelect ? edgeVoiceSelect.value : "ru-RU-DmitryNeural")
            : (backend === "piper"
                ? (piperVoiceSelect ? piperVoiceSelect.value : "ru_RU-ruslan-medium")
                : (sileroVoiceSelect ? sileroVoiceSelect.value : "eugene"));
        ttsTestProc.fallbackVal = sileroVoiceSelect ? sileroVoiceSelect.value : "eugene";
        ttsTestProc.fallbackPiperVal = piperVoiceSelect ? piperVoiceSelect.value : "ru_RU-ruslan-medium";
        ttsTestProc.speedVal = (speedPct / 100.0).toFixed(2);
        ttsTestProc.langVal = root.uiLanguage === "en" ? "en" : "ru";
        ttsTestProc.phraseVal = I18n.t(root.uiLanguage, "settings.ttsTest.phrase");
        ttsTestProc.venvVal = String(root.loadValue("speechVenv", "") || "").trim();
        ttsTestProc.stdinEnabled = true;
        ttsTestPlaying = true;
        ttsTestStatus = I18n.t(root.uiLanguage, "settings.ttsTest.playing");
        ttsTestProc.running = true;
    }

    component RegistryProviders: Column {
        id: regProviders
        width: parent ? parent.width : 0
        spacing: Theme.spacingM

        property var providers: ({})
        // The provider the chat is set to: the row list badges it.
        property string activeProviderId: ""
        property bool loadFailed: false
        property string loadError: ""
        property bool registryLoaded: false
        property string editorId: ""
        property bool jsonMode: false
        property string formError: ""
        property string listError: ""
        property var pendingEntry: null
        property string pendingId: ""
        property string pendingKey: ""
        property string pendingCommandText: ""
        property string pendingUrlValue: ""
        property bool pendingNeedsUrl: false
        readonly property string registryPath: Quickshell.env("PROVIDER_REGISTRY")
            || ((Quickshell.env("XDG_STATE_HOME")
                 || (Quickshell.env("HOME") + "/.local/state")) + "/dms-agent/providers.json")

        // The chat watches the same file; without a watcher here a provider
        // added from the CLI (or another window) stayed invisible until the
        // settings page was reopened.
        FileView {
            path: regProviders.registryPath
            watchChanges: true
            onFileChanged: regProviders.reload()
        }

        function reload() {
            if (listProc.running) return;
            registryLoaded = false;
            listProc.command = ["python3", root.registryScript, "list", "--json"];
            listProc.running = true;
        }
        Component.onCompleted: Qt.callLater(reload)

        Process {
            id: listProc
            // The python reason (corrupt file, unsupported version) is on
            // stderr; without this the UI showed a bare JSON parse error.
            stderr: StdioCollector {
                onStreamFinished: regProviders.listError = String(text).trim()
            }
            stdout: StdioCollector {
                onStreamFinished: {
                    const reason = regProviders.listError;
                    regProviders.listError = "";
                    try {
                        const data = JSON.parse(String(text).trim());
                        if (!data || !data.providers || typeof data.providers !== "object" || Array.isArray(data.providers))
                            throw new Error("invalid providers section");
                        regProviders.providers = data.providers;
                        root.externalProviders = regProviders.providers;
                        regProviders.loadFailed = false;
                        regProviders.registryLoaded = true;
                        regProviders.loadError = "";
                    } catch (e) {
                        regProviders.loadFailed = true;
                        regProviders.loadError = reason || String(text).trim() || String(e);
                    }
                }
            }
        }

        function saveProvider(pid, entry) {
            if (saveProc.running || keyProc.running) return;
            saveProc.pendingId = pid;
            saveProc.pendingEntry = JSON.stringify(entry);
            saveProc.errorText = "";
            saveProc.stdinEnabled = true;
            saveProc.running = true;
        }
        Process {
            id: saveProc
            property string pendingId: ""
            property string pendingEntry: ""
            property string errorText: ""
            command: ["python3", root.registryScript, "set-provider", pendingId]
            stdinEnabled: true
            onStarted: {
                write(pendingEntry);
                stdinEnabled = false;
            }
            stderr: StdioCollector { onStreamFinished: saveProc.errorText = String(text).trim() }
            onExited: (exitCode, exitStatus) => {
                if (exitCode !== 0 || exitStatus !== 0) {
                    regProviders.formError = I18n.t(root.uiLanguage, "settings.reg.saveFailed") + " " + errorText;
                    regProviders.pendingKey = "";
                    return;
                }
                regProviders.formError = "";
                if (regProviders.pendingKey !== "") {
                    regProviders.setKey(pendingId, regProviders.pendingKey);
                    regProviders.pendingKey = "";
                    formKeyField.text = "";
                    // The key write can still fail: keep the form (and its
                    // error line) in place until keyProc answers.
                } else {
                    // The entry is written: fold the form and show the row.
                    regProviders.cancelForm();
                }
                regProviders.reload();
            }
        }

        function removeProvider(pid) {
            removeProc.pendingId = pid;
            removeProc.running = true;
        }
        Process {
            id: removeProc
            property string pendingId: ""
            command: ["python3", root.registryScript, "remove-provider", pendingId]
            property string errorText: ""
            stderr: StdioCollector { onStreamFinished: removeProc.errorText = String(text).trim() }
            onExited: (exitCode, exitStatus) => {
                if (exitCode !== 0 || exitStatus !== 0) {
                    regProviders.loadFailed = true;
                    regProviders.loadError = errorText;
                    return;
                }
                if (regProviders.editorId === removeProc.pendingId) regProviders.cancelForm();
                regProviders.reload();
            }
        }

        // Keys for registry providers that need one (openai gateways). Same
        // channel as CvcKeySetting: stdin, never argv.
        function setKey(pid, key) {
            keyProc.pendingId = pid;
            keyProc.pendingKey = key;
            keyProc.errorText = "";
            keyProc.stdinEnabled = true;
            keyProc.running = true;
        }
        Process {
            id: keyProc
            property string pendingId: ""
            property string pendingKey: ""
            property string errorText: ""
            command: ["python3", root.registryScript, "set-key", pendingId]
            stdinEnabled: true
            onStarted: {
                write(pendingKey + "\n");
                pendingKey = "";
                stdinEnabled = false;
            }
            stderr: StdioCollector { onStreamFinished: keyProc.errorText = String(text).trim() }
            onExited: (exitCode, exitStatus) => {
                if (exitCode !== 0 || exitStatus !== 0)
                    regProviders.formError = I18n.t(root.uiLanguage, "settings.reg.keySaveFailed") + " " + errorText;
            }
        }

        // --- Add / edit form ---
        property string formId: ""        // "" = new
        property string pendingEditId: ""
        // The form is folded away until the user asks for it: a permanent
        // "New provider" block under the list made the header button look dead
        // (it only cleared an already empty form).
        property bool formVisible: false
        // Which field the last validation error belongs to: "" = a general
        // save error, otherwise the error sits under id/command/url.
        property string fieldError: ""
        property string fieldErrorField: ""

        function clearFieldError() {
            fieldError = "";
            fieldErrorField = "";
        }
        // validateEntry()/submit() speak in i18n keys; the form shows the text
        // under the offending field instead of one line below the buttons.
        function errorFieldFor(code) {
            if (code === "settings.reg.badId" || code === "settings.reg.reservedId"
                || code === "settings.reg.idConflict") return "id";
            if (code === "settings.reg.badUrl") return "url";
            if (code === "settings.reg.needCommand") return "command";
            return "";
        }
        function setFieldError(code) {
            formError = I18n.t(root.uiLanguage, code);
            fieldError = formError;
            fieldErrorField = errorFieldFor(code);
        }
        function startEdit(pid) {
            jsonMode = false;
            const e = providers[pid] || {};
            formId = pid;
            // A key typed for another provider must never be saved to this one.
            formKeyField.text = "";
            pendingEditId = pid;
            formAdapter = e.adapter || "acp";
            formTitle = e.title || "";
            formCommand = Array.isArray(e.command) ? e.command.join(" ") : String(e.command || "");
            formBaseUrl = e.baseUrl || "";
            formError = "";
            clearFieldError();
            formVisible = true;
        }
        function startNew() {
            jsonMode = false;
            formKeyField.text = "";
            formId = "";
            pendingEditId = "";
            formAdapter = "acp";
            formTitle = "";
            formCommand = "";
            formBaseUrl = "";
            formError = "";
            clearFieldError();
            formVisible = true;
        }
        function cancelForm() {
            jsonMode = false;
            formVisible = false;
            // A pending confirmation must not outlive the form it belonged to.
            confirmCommandDialog.visible = false;
            confirmUrlDialog.visible = false;
            formKeyField.text = "";
            formId = "";
            pendingEditId = "";
            formTitle = "";
            formCommand = "";
            formBaseUrl = "";
            formError = "";
            clearFieldError();
        }
        function validateEntry(pid, entry) {
            if (!/^[a-z0-9-]+$/.test(pid)) return "settings.reg.badId";
            // A registry id must not shadow a built-in provider: registry.py
            // refuses it too, but the form should say so before a round trip.
            if (Providers.all().some(p => p.id === pid)) return "settings.reg.reservedId";
            if (!entry || typeof entry !== "object" || Array.isArray(entry)) return "settings.reg.badEntry";
            if (Object.keys(entry).some(k => ["adapter", "title", "command", "baseUrl"].indexOf(k) < 0))
                return "settings.reg.badFields";
            if (["acp", "codex", "claude-cli", "openai"].indexOf(entry.adapter) < 0) return "settings.reg.badAdapter";
            if (entry.title !== undefined && typeof entry.title !== "string") return "settings.reg.badEntry";
            if (entry.adapter === "openai") {
                if (entry.command !== undefined || typeof entry.baseUrl !== "string") return "settings.reg.badEntry";
                const url = entry.baseUrl.trim().replace(/\/+$/, "");
                if (!/^(https:\/\/[a-z0-9.-]+(?::[0-9]+)?|https:\/\/\[[0-9a-f:]+\](?::[0-9]+)?|http:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?)(?:\/[a-z0-9._~!$&'()*+,;=:@%/-]*)?$/i.test(url))
                    return "settings.reg.badUrl";
                entry.baseUrl = url;
            } else {
                if (entry.baseUrl !== undefined || !Array.isArray(entry.command) || !entry.command.length
                    || entry.command.some(x => typeof x !== "string" || !x.length || /[\x00-\x1f\x7f]/.test(x)))
                    return "settings.reg.needCommand";
            }
            return "";
        }
        function prepareSave(pid, entry, key) {
            if (!registryLoaded || loadFailed || saveProc.running || keyProc.running) return;
            const error = validateEntry(pid, entry);
            if (error) {
                if (jsonMode) formError = I18n.t(root.uiLanguage, error);
                else setFieldError(error);
                return;
            }
            const old = providers[pid] || null;
            pendingId = pid;
            pendingEntry = entry;
            pendingKey = key;
            pendingCommandText = entry.command ? JSON.stringify(entry.command, null, 2) : "";
            pendingUrlValue = entry.baseUrl || "";
            pendingNeedsUrl = entry.adapter === "openai" && (!old || old.baseUrl !== entry.baseUrl);
            formError = "";
            clearFieldError();
            if (entry.command && (!old || JSON.stringify(old.command) !== JSON.stringify(entry.command)))
                confirmCommandDialog.visible = true;
            else
                confirmNext();
        }
        function confirmNext() {
            if (pendingNeedsUrl) {
                pendingNeedsUrl = false;
                confirmUrlDialog.visible = true;
            } else {
                saveProvider(pendingId, pendingEntry);
            }
        }
        function submit() {
            const pid = formId.trim();
            if ((pendingEditId && pid !== pendingEditId) || (!pendingEditId && Object.prototype.hasOwnProperty.call(providers, pid))) {
                setFieldError("settings.reg.idConflict");
                return;
            }
            const entry = Object.assign({}, providers[pid] || {});
            entry.adapter = formAdapter;
            entry.title = formTitle.trim() || pid;
            if (formAdapter === "openai") {
                delete entry.command;
                entry.baseUrl = formBaseUrl;
            } else {
                delete entry.baseUrl;
                entry.command = formCommand.trim().split(/\s+/).filter(Boolean);
            }
            prepareSave(pid, entry, formKeyField.text.trim());
        }
        function openJson(pid) {
            editorId = pid;
            jsonMode = true;
            formError = "";
            const entry = providers[pid];
            if (!entry || typeof entry !== "object" || Array.isArray(entry)
                || Object.keys(entry).some(k => ["adapter", "title", "command", "baseUrl"].indexOf(k) < 0)) {
                jsonEntry.text = "";
                formError = I18n.t(root.uiLanguage, "settings.reg.badFields");
                return;
            }
            jsonEntry.text = JSON.stringify(entry, null, 2);
        }
        function submitJson() {
            let entry;
            try {
                entry = JSON.parse(jsonEntry.text);
            } catch (e) {
                formError = I18n.t(root.uiLanguage, "settings.reg.badJson") + " " + String(e);
                return;
            }
            prepareSave(editorId, entry, "");
        }
        function commandText(e) {
            return Array.isArray(e.command) ? e.command.join(" ") : String(e.command || "");
        }

        property string formAdapter: "acp"
        property string formTitle: ""
        property string formCommand: ""
        property string formBaseUrl: ""

        RowLayout {
            width: parent.width
            spacing: Theme.spacingS
            StyledText {
                text: I18n.t(root.uiLanguage, "settings.reg.title")
                font.pixelSize: Theme.fontSizeMedium
                font.weight: Font.Bold
                color: Theme.surfaceText
                Layout.fillWidth: true
            }
            DankButton {
                // Opens the form below; without this the section had two
                // identical "Add" buttons and the header one did nothing.
                text: I18n.t(root.uiLanguage, "settings.reg.addProvider")
                onClicked: regProviders.startNew()
            }
        }

        StyledText {
            visible: regProviders.loadFailed
            width: parent.width
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontSizeSmall
            color: Theme.withAlpha(Theme.error, 0.9)
            text: I18n.t(root.uiLanguage, "settings.reg.loadFailed") + " " + regProviders.loadError
        }

        // --- Add / edit form ---
        // Above the list and folded away until asked for: the form used to sit
        // under the rows, always open, so the header button looked dead and the
        // editor could open off-screen.
        Column {
            width: parent.width
            spacing: Theme.spacingS
            visible: regProviders.formVisible && !regProviders.jsonMode
            // Opening the form must land the caret in the first field: a form
            // that appears without focus made the header button look half-done
            // and left the user to click the field themselves.
            // Opening the form must land the caret in the first field: a form
            // that appears without focus made the header button look half-done
            // and left the user to click the field themselves.
            onVisibleChanged: if (visible) Qt.callLater(function() { formIdField.forceActiveFocus(); })

            StyledText {
                width: parent.width
                text: regProviders.pendingEditId === ""
                      ? I18n.t(root.uiLanguage, "settings.reg.newProvider")
                      : I18n.t(root.uiLanguage, "settings.reg.editing") + " " + regProviders.pendingEditId
                font.pixelSize: Theme.fontSizeMedium
                font.weight: Font.Medium
                color: Theme.surfaceText
            }

            // What the adapter choice means: read it before picking one, not
            // after the buttons.
            StyledText {
                width: parent.width
                wrapMode: Text.WordWrap
                text: I18n.t(root.uiLanguage, "settings.reg.hint")
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.surfaceVariantText
            }

            RowLayout {
                width: parent.width
                spacing: Theme.spacingS
                DankTextField {
                    id: formIdField
                    Layout.fillWidth: true
                    placeholderText: I18n.t(root.uiLanguage, "settings.reg.idPlaceholder")
                    text: regProviders.formId
                    enabled: regProviders.pendingEditId === ""
                    onTextEdited: {
                        regProviders.formId = text;
                        regProviders.clearFieldError();
                    }
                }
                DDropdown {
                    id: formAdapterSelect
                    width: 160
                    text: ""
                    currentValue: regProviders.formAdapter === "acp" ? "ACP"
                                  : regProviders.formAdapter === "codex" ? "Codex"
                                  : regProviders.formAdapter === "claude-cli" ? "Claude CLI"
                                  : "OpenAI gateway"
                    options: ["ACP", "Codex", "Claude CLI", "OpenAI gateway"]
                    onValueChanged: newValue => {
                        regProviders.formAdapter = newValue === "ACP" ? "acp"
                            : newValue === "Codex" ? "codex"
                            : newValue === "Claude CLI" ? "claude-cli" : "openai";
                        regProviders.clearFieldError();
                    }
                }
            }

            StyledText {
                visible: regProviders.fieldErrorField === "id"
                width: parent.width
                wrapMode: Text.WordWrap
                text: regProviders.fieldError
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.withAlpha(Theme.error, 0.9)
            }

            DankTextField {
                id: formTitleField
                width: parent.width
                placeholderText: I18n.t(root.uiLanguage, "settings.reg.titlePlaceholder")
                text: regProviders.formTitle
                onTextEdited: regProviders.formTitle = text
            }

            DankTextField {
                id: formCommandField
                width: parent.width
                visible: regProviders.formAdapter !== "openai"
                placeholderText: I18n.t(root.uiLanguage, "settings.reg.commandPlaceholder")
                text: regProviders.formCommand
                onTextEdited: {
                    regProviders.formCommand = text;
                    regProviders.clearFieldError();
                }
            }

            StyledText {
                visible: regProviders.fieldErrorField === "command"
                width: parent.width
                wrapMode: Text.WordWrap
                text: regProviders.fieldError
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.withAlpha(Theme.error, 0.9)
            }

            DankTextField {
                id: formUrlField
                width: parent.width
                visible: regProviders.formAdapter === "openai"
                placeholderText: I18n.t(root.uiLanguage, "settings.reg.urlPlaceholder")
                text: regProviders.formBaseUrl
                onTextEdited: {
                    regProviders.formBaseUrl = text;
                    regProviders.clearFieldError();
                }
            }

            StyledText {
                visible: regProviders.fieldErrorField === "url"
                width: parent.width
                wrapMode: Text.WordWrap
                text: regProviders.fieldError
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.withAlpha(Theme.error, 0.9)
            }

            DankTextField {
                id: formKeyField
                width: parent.width
                // Only the OpenAI gateway bridge reads a key; an ACP/Codex
                // entry would store a secret nothing uses.
                visible: regProviders.formAdapter === "openai"
                placeholderText: I18n.t(root.uiLanguage, "settings.reg.keyPlaceholder")
                showPasswordToggle: true
                echoMode: TextInput.Password
            }

            // Save failures (write error, key error) have no field: they stay
            // in one line above the buttons.
            StyledText {
                visible: regProviders.formError !== "" && regProviders.fieldErrorField === ""
                width: parent.width
                wrapMode: Text.WordWrap
                text: regProviders.formError
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.withAlpha(Theme.error, 0.9)
            }

            Row {
                spacing: Theme.spacingS
                DankButton {
                    text: regProviders.pendingEditId === ""
                          ? I18n.t(root.uiLanguage, "settings.reg.add")
                          : I18n.t(root.uiLanguage, "settings.reg.save")
                    enabled: regProviders.registryLoaded && !regProviders.loadFailed && !saveProc.running && !keyProc.running
                    onClicked: regProviders.submit()
                }
                DankButton {
                    text: I18n.t(root.uiLanguage, "settings.reg.cancel")
                    onClicked: regProviders.cancelForm()
                }
            }
        }

        // --- JSON editor: one entry, never the keys section ---
        Column {
            width: parent.width
            spacing: Theme.spacingS
            visible: regProviders.jsonMode
            StyledText {
                width: parent.width
                wrapMode: Text.WordWrap
                text: I18n.t(root.uiLanguage, "settings.reg.jsonHint") + " " + regProviders.editorId
                color: Theme.surfaceVariantText
                font.pixelSize: Theme.fontSizeSmall
            }
            DankTextEdit {
                id: jsonEntry
                width: parent.width
                height: 240
                textColor: Theme.surfaceText
                font.pixelSize: Theme.fontSizeSmall
            }
            StyledText {
                visible: regProviders.formError !== ""
                width: parent.width
                wrapMode: Text.WordWrap
                text: regProviders.formError
                color: Theme.withAlpha(Theme.error, 0.9)
                font.pixelSize: Theme.fontSizeSmall
            }
            Row {
                spacing: Theme.spacingS
                DankButton {
                    text: I18n.t(root.uiLanguage, "settings.reg.save")
                    enabled: regProviders.registryLoaded && !regProviders.loadFailed && !saveProc.running && !keyProc.running
                    onClicked: regProviders.submitJson()
                }
                DankButton {
                    text: I18n.t(root.uiLanguage, "settings.reg.cancel")
                    onClicked: regProviders.cancelForm()
                }
            }
        }

        // Confirmations for the form sit right under it: a card placed after
        // the provider list opened off-screen and looked like nothing happened.
        // Command-change confirmation: the new argv will be executed as-is.
        Rectangle {
            id: confirmCommandDialog
            visible: false
            width: parent.width
            height: cmdCol.implicitHeight + Theme.spacingM * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHighest
            border.width: 1
            border.color: Theme.withAlpha(Theme.primary, 0.45)
            Column {
                id: cmdCol
                x: Theme.spacingM
                y: Theme.spacingM
                width: parent.width - Theme.spacingM * 2
                spacing: Theme.spacingS
                StyledText {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: I18n.t(root.uiLanguage, "settings.reg.confirmCommand") + "\n" + regProviders.pendingCommandText
                    font.pixelSize: Theme.fontSizeSmall
                    color: Theme.surfaceText
                }
                Row {
                    spacing: Theme.spacingS
                    DankButton {
                        text: I18n.t(root.uiLanguage, "settings.reg.cancel")
                        onClicked: confirmCommandDialog.visible = false
                    }
                    DankButton {
                        text: I18n.t(root.uiLanguage, "settings.reg.confirm")
                        onClicked: {
                            confirmCommandDialog.visible = false;
                            regProviders.confirmNext();
                        }
                    }
                }
            }
        }

        // URL-change confirmation: the stored API key would be sent to a new origin.
        Rectangle {
            id: confirmUrlDialog
            visible: false
            width: parent.width
            height: urlCol.implicitHeight + Theme.spacingM * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHighest
            border.width: 1
            border.color: Theme.withAlpha(Theme.primary, 0.45)
            Column {
                id: urlCol
                x: Theme.spacingM
                y: Theme.spacingM
                width: parent.width - Theme.spacingM * 2
                spacing: Theme.spacingS
                StyledText {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: I18n.t(root.uiLanguage, "settings.reg.confirmUrl") + "\n" + regProviders.pendingUrlValue
                    font.pixelSize: Theme.fontSizeSmall
                    color: Theme.surfaceText
                }
                Row {
                    spacing: Theme.spacingS
                    DankButton {
                        text: I18n.t(root.uiLanguage, "settings.reg.cancel")
                        onClicked: confirmUrlDialog.visible = false
                    }
                    DankButton {
                        text: I18n.t(root.uiLanguage, "settings.reg.confirm")
                        onClicked: {
                            confirmUrlDialog.visible = false;
                            regProviders.confirmNext();
                        }
                    }
                }
            }
        }

        // Rows: one per registry provider.
        Column {
            width: parent.width
            spacing: Theme.spacingXS
            visible: Object.keys(regProviders.providers).length > 0

            Repeater {
                model: Object.keys(regProviders.providers)
                delegate: Rectangle {
                    id: regRow
                    required property string modelData
                    readonly property var entry: regProviders.providers[modelData] || {}
                    width: parent.width
                    height: regRowInner.implicitHeight + Theme.spacingS * 2
                    radius: Theme.cornerRadius
                    color: Theme.withAlpha(Theme.surfaceVariant, 0.3)

                    Column {
                        id: regRowInner
                        anchors.fill: parent
                        anchors.margins: Theme.spacingS
                        spacing: Theme.spacingXXS

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS
                            StyledText {
                                text: modelData
                                font.pixelSize: Theme.fontSizeSmall
                                font.weight: Font.Medium
                                color: Theme.surfaceText
                                Layout.fillWidth: true
                                wrapMode: Text.NoWrap
                                elide: Text.ElideRight
                            }
                            // Which provider the chat runs: without this the
                            // list gave no sign that one of the rows is active.
                            StyledText {
                                visible: modelData === regProviders.activeProviderId
                                text: I18n.t(root.uiLanguage, "settings.reg.inUse")
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.primary
                                wrapMode: Text.NoWrap
                                Layout.alignment: Qt.AlignVCenter
                            }
                            StyledText {
                                text: regRow.entry.adapter || ""
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceVariantText
                            }
                        }

                        // Executed program / gateway address, visible without opening the editor.
                        StyledText {
                            visible: Array.isArray(regRow.entry.command)
                            width: parent.width
                            text: I18n.t(root.uiLanguage, "settings.reg.runs") + " " + regProviders.commandText(regRow.entry)
                            font.pixelSize: Theme.fontSizeSmall
                            color: Theme.surfaceVariantText
                            elide: Text.ElideMiddle
                        }
                        StyledText {
                            visible: !!regRow.entry.baseUrl
                            width: parent.width
                            text: I18n.t(root.uiLanguage, "settings.reg.gateway") + " " + regRow.entry.baseUrl
                            font.pixelSize: Theme.fontSizeSmall
                            color: Theme.surfaceVariantText
                            elide: Text.ElideMiddle
                        }

                        // Actions on their own line: inline with the id they
                        // overran the row and the button covered the JSON link.
                        Row {
                            anchors.right: parent.right
                            spacing: Theme.spacingS
                            // The everyday action carries the button; JSON and
                            // removal stay quiet links so the eye lands on "Edit".
                            DankButton {
                                text: I18n.t(root.uiLanguage, "settings.reg.edit")
                                onClicked: regProviders.startEdit(modelData)
                            }
                            Rectangle {
                                width: jsonRow.width + Theme.spacingS; height: Theme.iconSize
                                radius: Theme.cornerRadius
                                color: jsonArea.containsMouse ? Theme.withAlpha(Theme.primary, 0.2) : "transparent"
                                Row {
                                    id: jsonRow
                                    anchors.centerIn: parent
                                    spacing: Theme.spacingXXS
                                    DankIcon { name: "code"; size: Theme.iconSizeSmall; color: jsonArea.containsMouse ? Theme.primary : Theme.surfaceVariantText; anchors.verticalCenter: parent.verticalCenter }
                                    StyledText { text: I18n.t(root.uiLanguage, "settings.reg.jsonEdit"); font.pixelSize: Theme.fontSizeSmall; color: jsonArea.containsMouse ? Theme.primary : Theme.surfaceVariantText; anchors.verticalCenter: parent.verticalCenter }
                                }
                                MouseArea {
                                    id: jsonArea
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: regProviders.openJson(modelData)
                                }
                            }
                            Rectangle {
                                width: delRow.width + Theme.spacingS; height: Theme.iconSize
                                radius: Theme.cornerRadius
                                color: delArea.containsMouse ? Theme.withAlpha(Theme.danger, 0.2) : "transparent"
                                Row {
                                    id: delRow
                                    anchors.centerIn: parent
                                    spacing: Theme.spacingXXS
                                    DankIcon { name: "delete"; size: Theme.iconSizeSmall; color: delArea.containsMouse ? Theme.danger : Theme.surfaceVariantText; anchors.verticalCenter: parent.verticalCenter }
                                    StyledText { text: I18n.t(root.uiLanguage, "settings.reg.remove"); font.pixelSize: Theme.fontSizeSmall; color: delArea.containsMouse ? Theme.danger : Theme.surfaceVariantText; anchors.verticalCenter: parent.verticalCenter }
                                }
                                MouseArea {
                                    id: delArea
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: {
                                        regProviders.confirmRemoveId = modelData;
                                        regProviders.confirmRemoveTitle = regRow.entry.title || modelData;
                                        confirmRemoveDialog.visible = true;
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        // Remove confirmation: the registry entry disappears from this and every
        // future session list; history rows of that provider stop resolving.
        property string confirmRemoveId: ""
        property string confirmRemoveTitle: ""
        Rectangle {
            id: confirmRemoveDialog
            visible: false
            width: parent.width
            height: rmCol.implicitHeight + Theme.spacingM * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHighest
            border.width: 1
            border.color: Theme.withAlpha(Theme.danger, 0.45)
            Column {
                id: rmCol
                x: Theme.spacingM
                y: Theme.spacingM
                width: parent.width - Theme.spacingM * 2
                spacing: Theme.spacingS
                StyledText {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: I18n.t(root.uiLanguage, "settings.reg.confirmRemove") + "\n" + regProviders.confirmRemoveId + " (" + regProviders.confirmRemoveTitle + ")"
                    font.pixelSize: Theme.fontSizeSmall
                    color: Theme.surfaceText
                }
                Row {
                    spacing: Theme.spacingS
                    DankButton {
                        text: I18n.t(root.uiLanguage, "settings.reg.cancel")
                        onClicked: confirmRemoveDialog.visible = false
                    }
                    DankButton {
                        text: I18n.t(root.uiLanguage, "settings.reg.remove")
                        onClicked: {
                            regProviders.removeProvider(regProviders.confirmRemoveId);
                            confirmRemoveDialog.visible = false;
                        }
                    }
                }
            }
        }

    }

    // Sign-in state of the provider the chat will run. The chat already refuses
    // to start with a hint, but the reason belongs here too — settings is where
    // the user looks before the first message. Each provider checks its own
    // source (OAuth files, an API key, `claude auth status`).
    component ProviderSignIn: Column {
        id: signIn
        width: parent.width
        spacing: Theme.spacingXXS

        // Passed in at the use site: an id from the enclosing file is not visible
        // inside an inline component, and `root.<id>` is not a property at all.
        property string providerId: "claude"
        readonly property string secretsScript: decodeURIComponent(String(Qt.resolvedUrl("provider_secrets.py")).replace(/^file:\/\//, ""))
        // The hint comes from the same table the chat uses, so the two cannot
        // drift apart.
        function hint(provider) {
            const key = Providers.hintKey(Providers.byId(provider));
            return I18n.t(root.uiLanguage, I18n.has(root.uiLanguage, key) ? key : "loginHint.generic");
        }
        property string state: ""      // "set" | "missing" | ""
        property bool refreshQueued: false

        onProviderIdChanged: refresh()
        Component.onCompleted: Qt.callLater(refresh)

        // The command is built here, not bound: a binding on `providerId` is
        // re-evaluated after this change handler, so the first check after a
        // provider switch would still run against the previous provider. A
        // check already in flight is not restarted; the latest provider is
        // checked right after it exits.
        function refresh() {
            if (check.running) {
                refreshQueued = true;
                return;
            }
            check.command = ["python3", secretsScript, "check", providerId];
            check.running = true;
        }

        Process {
            id: check
            onExited: {
                if (signIn.refreshQueued) {
                    signIn.refreshQueued = false;
                    signIn.refresh();
                }
            }
            stdout: StdioCollector {
                onStreamFinished: signIn.state = String(text).trim()
            }
        }

        StyledText {
            visible: signIn.state === "missing"
            width: parent.width
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontSizeSmall
            color: Theme.withAlpha(Theme.error, 0.9)
            text: I18n.t(root.uiLanguage, "error.notLoggedIn") + ". " + signIn.hint(signIn.providerId)
        }
    }

    // Properties of a node are only populated while something holds it.
    PwObjectTracker { objects: root.micNodes }

    // Plain Columns, not ColumnLayout: DMS setting widgets size themselves with
    // width: parent.width, which a Layout overrides with their tiny implicit width.
    Column {
        width: parent.width
        spacing: Theme.spacingM

        StyledText {
            text: I18n.t(root.uiLanguage, "settings.title")
            font.pixelSize: Theme.fontSizeLarge
            font.weight: Font.Bold
            color: Theme.surfaceText
        }

        // Collapsible User Guide right below DMS's "Plugin Information" header
        StyledRect {
            id: userGuideCard
            width: parent.width
            height: guideCol.implicitHeight + Theme.spacingL * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHigh

            property bool expanded: false
            property string activeTab: "basics"

            Column {
                id: guideCol
                x: Theme.spacingL
                y: Theme.spacingL
                width: parent.width - Theme.spacingL * 2
                spacing: Theme.spacingM

                RowLayout {
                    width: parent.width
                    spacing: Theme.spacingM

                    Column {
                        Layout.fillWidth: true
                        spacing: 2

                        StyledText {
                            text: I18n.t(root.uiLanguage, "settings.guide.title")
                            font.pixelSize: Theme.fontSizeMedium
                            font.weight: Font.Bold
                            color: Theme.surfaceText
                        }

                        StyledText {
                            width: parent.width
                            text: I18n.t(root.uiLanguage, "settings.guide.subtitle")
                            font.pixelSize: Theme.fontSizeSmall
                            color: Theme.surfaceVariantText
                            wrapMode: Text.WordWrap
                        }
                    }

                    DankButton {
                        text: userGuideCard.expanded
                              ? I18n.t(root.uiLanguage, "settings.guide.close")
                              : I18n.t(root.uiLanguage, "settings.guide.open")
                        onClicked: userGuideCard.expanded = !userGuideCard.expanded
                    }
                }

                Column {
                    visible: userGuideCard.expanded
                    width: parent.width
                    spacing: Theme.spacingS

                    Flow {
                        width: parent.width
                        spacing: Theme.spacingS

                        Repeater {
                            model: ["basics", "buttons", "providers", "voice", "messengers"]
                            delegate: DankButton {
                                required property string modelData
                                readonly property bool isCurrent: userGuideCard.activeTab === modelData
                                text: (isCurrent ? "• " : "") + I18n.t(root.uiLanguage, "settings.guide.tab." + modelData)
                                onClicked: userGuideCard.activeTab = modelData
                            }
                        }
                    }

                    StyledRect {
                        width: parent.width
                        height: guideBodyText.implicitHeight + Theme.spacingM * 2
                        radius: Theme.cornerRadius - Theme.spacingXXS
                        color: Theme.surfaceContainer
                        border.width: 1
                        border.color: Theme.withAlpha(Theme.primary, 0.4)

                        TextEdit {
                            id: guideBodyText
                            x: Theme.spacingM
                            y: Theme.spacingM
                            width: parent.width - Theme.spacingM * 2
                            readOnly: true
                            selectByMouse: true
                            wrapMode: Text.WordWrap
                            font.pixelSize: Theme.fontSizeSmall
                            color: Theme.surfaceText
                            text: I18n.t(root.uiLanguage, "settings.guide.body." + userGuideCard.activeTab)
                        }
                    }
                }
            }
        }

        StyledRect {
            width: parent.width
            height: settingsCol.implicitHeight + Theme.spacingL * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHigh

            Column {
                id: settingsCol
                x: Theme.spacingL
                y: Theme.spacingL
                width: parent.width - Theme.spacingL * 2
                spacing: Theme.spacingM

                StyledText {
                    text: I18n.t(root.uiLanguage, "settings.section.provider")
                    font.pixelSize: Theme.fontSizeMedium
                    font.weight: Font.Bold
                    color: Theme.surfaceText
                }

                RegistryProviders {
                    id: registryProviders
                    activeProviderId: providerSelect.value || "claude"
                }

                SavedSelection {
                    id: providerSelect
                    settingKey: "provider"
                    label: I18n.t(root.uiLanguage, "settings.agent.label")
                    description: I18n.t(root.uiLanguage, "settings.agent.desc")
                    defaultValue: "claude"
                    options: providerOptions
                }

                ProviderSignIn {
                    providerId: providerSelect.value || "claude"
                }

                // CheapVibeCode speaks the Claude Code protocol on their gateway and
                // needs an API key. It is kept out of plugin settings on purpose: those
                // are synced between machines by ccsync, keys must not travel.
                CvcKeySetting {
                    visible: providerSelect.value === "cvc"
                }

                // Local Ollama VRAM management: unloads active Ollama models and
                // idle Whisper so GPU memory can be reclaimed in one click.
                RowLayout {
                    width: parent.width
                    spacing: Theme.spacingM
                    visible: providerSelect.value === "ollama"

                    DankButton {
                        text: I18n.t(root.uiLanguage, root.vramFreeBusy ? "settings.ollama.vram.busy" : "settings.ollama.vram.btn")
                        enabled: !root.vramFreeBusy
                        onClicked: root.runFreeVram()
                    }
                    StyledText {
                        visible: root.vramFreeStatus !== ""
                        text: root.vramFreeStatus
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.surfaceVariantText
                        wrapMode: Text.WordWrap
                        Layout.fillWidth: true
                    }
                }

                StyledText {
                    text: I18n.t(root.uiLanguage, "settings.section.model")
                    font.pixelSize: Theme.fontSizeMedium
                    font.weight: Font.Bold
                    color: Theme.surfaceText
                }

                StringSetting {
                    id: modelSetting
                    settingKey: "claudeModel"
                    label: I18n.t(root.uiLanguage, "settings.model.label")
                    description: I18n.t(root.uiLanguage, "settings.model.desc")
                    placeholder: "haiku"
                    defaultValue: "haiku"
                }

                StringSetting {
                    settingKey: "effort"
                    label: I18n.t(root.uiLanguage, "settings.effort.label")
                    description: I18n.t(root.uiLanguage, "settings.effort.desc")
                    placeholder: "auto"
                    defaultValue: ""
                }

                ToggleSetting {
                    settingKey: "restoreSessionModel"
                    label: I18n.t(root.uiLanguage, "settings.sessionModel.label")
                    description: I18n.t(root.uiLanguage, "settings.sessionModel.desc")
                    defaultValue: true
                }

                StringSetting {
                    settingKey: "workDir"
                    label: I18n.t(root.uiLanguage, "settings.workDir.label")
                    description: I18n.t(root.uiLanguage, "settings.workDir.desc")
                    placeholder: "~/projects/my-app"
                    defaultValue: ""
                }

                SavedSelection {
                    id: permissionSelect
                    settingKey: "permissionMode"
                    label: I18n.t(root.uiLanguage, "settings.permissions.label")
                    description: permissionModeDesc
                    defaultValue: "auto"
                    options: permissionModeOptions
                }

                StringSetting {
                    settingKey: "maxTokens"
                    label: I18n.t(root.uiLanguage, "settings.maxTokens.label")
                    description: I18n.t(root.uiLanguage, "settings.maxTokens.desc")
                    placeholder: "1024"
                    defaultValue: "1024"
                }

                StyledText {
                    text: I18n.t(root.uiLanguage, "settings.section.prompt")
                    font.pixelSize: Theme.fontSizeMedium
                    font.weight: Font.Bold
                    color: Theme.surfaceText
                    topPadding: Theme.spacingS
                }

                StringSetting {
                    settingKey: "systemPrompt"
                    label: I18n.t(root.uiLanguage, "settings.systemPrompt.label")
                    description: I18n.t(root.uiLanguage, "settings.systemPrompt.desc")
                    placeholder: I18n.t(root.uiLanguage, "settings.systemPrompt.placeholder")
                    defaultValue: ""
                }

                ToggleSetting {
                    id: memoryEnabledToggle
                    settingKey: "memoryEnabled"
                    label: I18n.t(root.uiLanguage, "settings.memory.label")
                    description: I18n.t(root.uiLanguage, "settings.memory.desc")
                    defaultValue: true
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.spacingM
                    visible: memoryEnabledToggle.value

                    DankButton {
                        text: I18n.t(root.uiLanguage, "settings.memory.open")
                        onClicked: {
                            openMemoryProc.running = false;
                            openMemoryProc.running = true;
                        }
                    }

                    StyledText {
                        Layout.fillWidth: true
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.surfaceVariantText
                        elide: Text.ElideRight
                        text: (root.memoryStatusInfo && root.memoryStatusInfo.exists)
                            ? I18n.t(root.uiLanguage, "settings.memory.status", {
                                lines: root.memoryStatusInfo.lines || 0,
                                max: root.memoryStatusInfo.max_lines || 200
                            })
                            : I18n.t(root.uiLanguage, "settings.memory.statusEmpty")
                    }
                }
            }
        }

        StyledRect {
            width: parent.width
            height: themeCol.implicitHeight + Theme.spacingL * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHigh

            Column {
                id: themeCol
                x: Theme.spacingL
                y: Theme.spacingL
                width: parent.width - Theme.spacingL * 2
                spacing: Theme.spacingM

                StyledText {
                    text: I18n.t(root.uiLanguage, "settings.section.appearance")
                    font.pixelSize: Theme.fontSizeMedium
                    font.weight: Font.Bold
                    color: Theme.surfaceText
                }

                SavedSelection {
                    settingKey: "themePreset"
                    label: I18n.t(root.uiLanguage, "settings.theme.label")
                    description: I18n.t(root.uiLanguage, "settings.theme.desc")
                    defaultValue: "dms"
                    options: [
                        { label: I18n.t(root.uiLanguage, "settings.theme.dms"), value: "dms" },
                        { label: I18n.t(root.uiLanguage, "settings.theme.neon"), value: "neon" },
                        { label: I18n.t(root.uiLanguage, "settings.theme.umbrella"), value: "umbrella" },
                        { label: I18n.t(root.uiLanguage, "settings.theme.dark"), value: "dark" },
                        { label: I18n.t(root.uiLanguage, "settings.theme.light"), value: "light" }
                    ]
                }

                NumberSetting {
                    settingKey: "uiScale"
                    label: I18n.t(root.uiLanguage, "settings.scale.label")
                    description: I18n.t(root.uiLanguage, "settings.scale.desc")
                    defaultValue: 100
                    minimum: 80
                    maximum: 125
                    unit: "%"
                }

                ToggleSetting {
                    id: customToggle
                    settingKey: "themeCustomOn"
                    label: I18n.t(root.uiLanguage, "settings.customColors.label")
                    description: I18n.t(root.uiLanguage, "settings.customColors.desc")
                    defaultValue: false
                }

                Column {
                    width: parent.width
                    spacing: Theme.spacingM
                    visible: customToggle.value

                    ColorSetting { settingKey: "themeColor_accent"; label: I18n.t(root.uiLanguage, "settings.color.accent"); description: I18n.t(root.uiLanguage, "settings.color.accent.desc"); defaultValue: AgentTheme.primary.toString() }
                    ColorSetting { settingKey: "themeColor_panel"; label: I18n.t(root.uiLanguage, "settings.color.panel"); description: I18n.t(root.uiLanguage, "settings.color.panel.desc"); defaultValue: AgentTheme.surfaceContainer.toString() }
                    ColorSetting { settingKey: "themeColor_text"; label: I18n.t(root.uiLanguage, "settings.color.text"); defaultValue: AgentTheme.surfaceText.toString() }
                    ColorSetting { settingKey: "themeColor_outline"; label: I18n.t(root.uiLanguage, "settings.color.outline"); defaultValue: AgentTheme.outlineVariant.toString() }
                    ColorSetting { settingKey: "themeColor_neonFrom"; label: I18n.t(root.uiLanguage, "settings.color.neonFrom"); description: I18n.t(root.uiLanguage, "settings.color.neonFrom.desc"); defaultValue: AgentTheme.neon0.toString() }
                    ColorSetting { settingKey: "themeColor_neonTo"; label: I18n.t(root.uiLanguage, "settings.color.neonTo"); description: I18n.t(root.uiLanguage, "settings.color.neonTo.desc"); defaultValue: AgentTheme.neon3.toString() }
                }

                ToggleSetting {
                    id: advancedToggle
                    settingKey: "themeAdvancedOn"
                    label: I18n.t(root.uiLanguage, "settings.advanced.label")
                    description: I18n.t(root.uiLanguage, "settings.advanced.desc")
                    defaultValue: false
                }

                Column {
                    width: parent.width
                    spacing: Theme.spacingM
                    visible: advancedToggle.value

                    Repeater {
                        model: [
                            { key: "primary" },
                            { key: "primaryText" },
                            { key: "surface" },
                            { key: "surfaceContainer" },
                            { key: "surfaceContainerHighest" },
                            { key: "surfaceVariant" },
                            { key: "surfaceText" },
                            { key: "surfaceVariantText" },
                            { key: "outlineVariant" },
                            { key: "hoverTint" },
                            { key: "error" },
                            { key: "danger" },
                            { key: "warning" },
                            { key: "neon0" },
                            { key: "neon1" },
                            { key: "neon2" },
                            { key: "neon3" }
                        ]
                        delegate: ColorSetting {
                            required property var modelData
                            settingKey: "themeAdv_" + modelData.key
                            label: I18n.t(root.uiLanguage, "settings.role." + modelData.key)
                            defaultValue: AgentTheme[modelData.key].toString()
                        }
                    }
                }
            }
        }

        StyledRect {
            width: parent.width
            height: shellCol.implicitHeight + Theme.spacingL * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHigh

            Column {
                id: shellCol
                x: Theme.spacingL
                y: Theme.spacingL
                width: parent.width - Theme.spacingL * 2
                spacing: Theme.spacingM

                StyledText {
                    text: I18n.t(root.uiLanguage, "settings.section.bar")
                    font.pixelSize: Theme.fontSizeMedium
                    font.weight: Font.Bold
                    color: Theme.surfaceText
                }

                NumberSetting {
                    settingKey: "bubbleFontSize"
                    label: I18n.t(root.uiLanguage, "settings.textSize.label")
                    description: I18n.t(root.uiLanguage, "settings.textSize.desc")
                    defaultValue: 13
                    minimum: 11
                    maximum: 22
                    unit: "px"
                }

                NumberSetting {
                    settingKey: "panelHeightPercent"
                    label: I18n.t(root.uiLanguage, "settings.chatHeight.label")
                    description: I18n.t(root.uiLanguage, "settings.chatHeight.desc")
                    defaultValue: 75
                    minimum: 40
                    maximum: 95
                    unit: "%"
                }

                NumberSetting {
                    settingKey: "backgroundOpacity"
                    label: I18n.t(root.uiLanguage, "settings.transparency.label")
                    description: I18n.t(root.uiLanguage, "settings.transparency.desc")
                    defaultValue: 100
                    minimum: 30
                    maximum: 100
                    unit: "%"
                }

                ToggleSetting {
                    settingKey: "liquidGlass"
                    label: I18n.t(root.uiLanguage, "settings.glass.label")
                    description: I18n.t(root.uiLanguage, "settings.glass.desc")
                    defaultValue: false
                }

                ToggleSetting {
                    settingKey: "updateNotify"
                    label: I18n.t(root.uiLanguage, "settings.updateNotice.label")
                    description: I18n.t(root.uiLanguage, "settings.updateNotice.desc")
                    defaultValue: false
                }

                StringSetting {
                    settingKey: "pillLabel"
                    label: I18n.t(root.uiLanguage, "settings.pill.label")
                    description: I18n.t(root.uiLanguage, "settings.pill.desc")
                    placeholder: "Jarvis"
                    defaultValue: "Jarvis"
                }

                StringSetting {
                    settingKey: "hotkey"
                    label: I18n.t(root.uiLanguage, "settings.hotkey.label")
                    description: I18n.t(root.uiLanguage, "settings.hotkey.desc")
                    placeholder: I18n.t(root.uiLanguage, "settings.hotkey.placeholder")
                    defaultValue: ""
                }
            }
        }

        StyledRect {
            width: parent.width
            height: voiceCol.implicitHeight + Theme.spacingL * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHigh

            Column {
                id: voiceCol
                x: Theme.spacingL
                y: Theme.spacingL
                width: parent.width - Theme.spacingL * 2
                spacing: Theme.spacingM

                StyledText {
                    text: I18n.t(root.uiLanguage, "settings.section.voice")
                    font.pixelSize: Theme.fontSizeMedium
                    font.weight: Font.Bold
                    color: Theme.surfaceText
                }

                SavedSelection {
                    settingKey: "voiceMicMode"
                    label: I18n.t(root.uiLanguage, "settings.voiceMicMode.label")
                    description: I18n.t(root.uiLanguage, "settings.voiceMicMode.desc")
                    defaultValue: "dictate"
                    options: [
                        { label: I18n.t(root.uiLanguage, "settings.voiceMicMode.dictate"), value: "dictate" },
                        { label: I18n.t(root.uiLanguage, "settings.voiceMicMode.dialog"), value: "dialog" }
                    ]
                }

                StringSetting {
                    settingKey: "voiceDialogHotkey"
                    label: I18n.t(root.uiLanguage, "settings.voiceHotkey.label")
                    description: I18n.t(root.uiLanguage, "settings.voiceHotkey.desc")
                    placeholder: I18n.t(root.uiLanguage, "settings.voiceHotkey.placeholder")
                    defaultValue: ""
                }

                ToggleSetting {
                    id: silenceStopToggle
                    settingKey: "voiceSilenceStop"
                    label: I18n.t(root.uiLanguage, "settings.silenceStop.label")
                    description: I18n.t(root.uiLanguage, "settings.silenceStop.desc")
                    defaultValue: true
                }

                NumberSetting {
                    visible: silenceStopToggle.value
                    settingKey: "voiceSilenceMs"
                    label: I18n.t(root.uiLanguage, "settings.silenceMs.label")
                    description: I18n.t(root.uiLanguage, "settings.silenceMs.desc")
                    defaultValue: 1500
                    minimum: 800
                    maximum: 3000
                    unit: " ms"
                }

                ToggleSetting {
                    settingKey: "voiceFollowUp"
                    label: I18n.t(root.uiLanguage, "settings.followUp.label")
                    description: I18n.t(root.uiLanguage, "settings.followUp.desc")
                    defaultValue: true
                }

                SavedSelection {
                    settingKey: "voiceModel"
                    label: I18n.t(root.uiLanguage, "settings.whisper.label")
                    description: I18n.t(root.uiLanguage, "settings.whisper.desc")
                    defaultValue: "auto"
                    options: [
                        { label: I18n.t(root.uiLanguage, "settings.whisper.auto"), value: "auto" },
                        { label: I18n.t(root.uiLanguage, "settings.whisper.gpu"), value: "large-v3-turbo" },
                        { label: I18n.t(root.uiLanguage, "settings.whisper.medium"), value: "medium" },
                        { label: I18n.t(root.uiLanguage, "settings.whisper.small"), value: "small" },
                        { label: I18n.t(root.uiLanguage, "settings.whisper.base"), value: "base" }
                    ]
                }

                StringSetting {
                    settingKey: "voiceLanguage"
                    label: I18n.t(root.uiLanguage, "settings.language.label")
                    description: I18n.t(root.uiLanguage, "settings.language.desc")
                    placeholder: "auto"
                    defaultValue: "auto"
                }

                SavedSelection {
                    settingKey: "voiceDevice"
                    label: I18n.t(root.uiLanguage, "settings.mic.label")
                    description: I18n.t(root.uiLanguage, "settings.mic.desc")
                    defaultValue: ""
                    options: micOptions
                }

                ToggleSetting {
                    settingKey: "voiceWarmup"
                    label: I18n.t(root.uiLanguage, "settings.warmup.label")
                    description: I18n.t(root.uiLanguage, "settings.warmup.desc")
                    defaultValue: false
                }

                StringSetting {
                    settingKey: "voiceVenv"
                    label: I18n.t(root.uiLanguage, "settings.venv.label")
                    description: I18n.t(root.uiLanguage, "settings.venv.desc")
                    placeholder: I18n.t(root.uiLanguage, "settings.venv.placeholder")
                    defaultValue: ""
                }
            }
        }

        StyledRect {
            width: parent.width
            height: ttsCol.implicitHeight + Theme.spacingL * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHigh

            Column {
                id: ttsCol
                x: Theme.spacingL
                y: Theme.spacingL
                width: parent.width - Theme.spacingL * 2
                spacing: Theme.spacingM

                StyledText {
                    text: I18n.t(root.uiLanguage, "settings.section.tts")
                    font.pixelSize: Theme.fontSizeMedium
                    font.weight: Font.Bold
                    color: Theme.surfaceText
                }

                SavedSelection {
                    id: ttsBackendSelect
                    settingKey: "ttsBackend"
                    label: I18n.t(root.uiLanguage, "settings.ttsBackend.label")
                    description: I18n.t(root.uiLanguage, "settings.ttsBackend.desc")
                    defaultValue: "silero"
                    options: [
                        { label: I18n.t(root.uiLanguage, "settings.ttsBackend.silero"), value: "silero" },
                        { label: I18n.t(root.uiLanguage, "settings.ttsBackend.edge"), value: "edge" },
                        { label: I18n.t(root.uiLanguage, "settings.ttsBackend.piper"), value: "piper" },
                        { label: I18n.t(root.uiLanguage, "settings.ttsBackend.off"), value: "off" }
                    ]
                }

                Column {
                    width: parent.width
                    spacing: Theme.spacingM
                    visible: ttsBackendSelect.value !== "off"

                    SavedSelection {
                        settingKey: "ttsAutoMode"
                        label: I18n.t(root.uiLanguage, "settings.ttsAutoMode.label")
                        description: I18n.t(root.uiLanguage, "settings.ttsAutoMode.desc")
                        defaultValue: "voice"
                        options: [
                            { label: I18n.t(root.uiLanguage, "settings.ttsAutoMode.voice"), value: "voice" },
                            { label: I18n.t(root.uiLanguage, "settings.ttsAutoMode.always"), value: "always" },
                            { label: I18n.t(root.uiLanguage, "settings.ttsAutoMode.manual"), value: "manual" }
                        ]
                    }

                    SavedSelection {
                        id: edgeVoiceSelect
                        visible: ttsBackendSelect.value === "edge"
                        settingKey: "ttsEdgeVoice"
                        label: I18n.t(root.uiLanguage, "settings.ttsEdgeVoice.label")
                        description: I18n.t(root.uiLanguage, "settings.ttsEdgeVoice.desc")
                        defaultValue: "ru-RU-DmitryNeural"
                        options: root.edgeVoiceOptions
                    }

                    SavedSelection {
                        id: sileroVoiceSelect
                        visible: ttsBackendSelect.value === "silero" || ttsBackendSelect.value === "edge"
                        settingKey: "ttsSileroVoice"
                        label: I18n.t(root.uiLanguage, ttsBackendSelect.value === "edge"
                            ? "settings.ttsSileroVoice.fallbackLabel" : "settings.ttsSileroVoice.label")
                        description: I18n.t(root.uiLanguage, "settings.ttsSileroVoice.desc")
                        defaultValue: "eugene"
                        options: root.sileroVoiceOptions
                    }

                    SavedSelection {
                        id: piperVoiceSelect
                        visible: ttsBackendSelect.value === "piper"
                        settingKey: "ttsPiperVoice"
                        label: I18n.t(root.uiLanguage, "settings.ttsPiperVoice.label")
                        description: I18n.t(root.uiLanguage, "settings.ttsPiperVoice.desc")
                        defaultValue: "ru_RU-ruslan-medium"
                        options: root.piperVoiceOptions
                    }

                    NumberSetting {
                        settingKey: "ttsSpeedPercent"
                        label: I18n.t(root.uiLanguage, "settings.ttsSpeed.label")
                        description: I18n.t(root.uiLanguage, "settings.ttsSpeed.desc")
                        defaultValue: 100
                        minimum: 75
                        maximum: 150
                        unit: "%"
                    }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.spacingM
                        DankButton {
                            text: I18n.t(root.uiLanguage, root.ttsTestPlaying ? "settings.ttsTest.stop" : "settings.ttsTest.btn")
                            onClicked: root.runTtsTest()
                        }
                        StyledText {
                            visible: root.ttsTestStatus !== ""
                            text: root.ttsTestStatus
                            font.pixelSize: Theme.fontSizeSmall
                            color: Theme.surfaceVariantText
                            elide: Text.ElideRight
                            Layout.fillWidth: true
                        }
                    }

                    StringSetting {
                        settingKey: "speechVenv"
                        label: I18n.t(root.uiLanguage, "settings.speechVenv.label")
                        description: I18n.t(root.uiLanguage, "settings.speechVenv.desc")
                        placeholder: I18n.t(root.uiLanguage, "settings.speechVenv.placeholder")
                        defaultValue: ""
                    }
                }
            }
        }

        StyledRect {
            id: wakeCard
            width: parent.width
            height: wakeCol.implicitHeight + Theme.spacingL * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHigh
            property bool showWakeHelp: false

            Column {
                id: wakeCol
                x: Theme.spacingL
                y: Theme.spacingL
                width: parent.width - Theme.spacingL * 2
                spacing: Theme.spacingM

                RowLayout {
                    width: parent.width
                    spacing: Theme.spacingS

                    StyledText {
                        text: I18n.t(root.uiLanguage, "settings.section.wake")
                        font.pixelSize: Theme.fontSizeMedium
                        font.weight: Font.Bold
                        color: Theme.surfaceText
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                    }

                    StyledRect {
                        width: 22
                        height: 22
                        radius: 11
                        Layout.alignment: Qt.AlignVCenter
                        color: wakeCard.showWakeHelp ? Theme.primary : Theme.surfaceContainer
                        border.width: 1
                        border.color: wakeCard.showWakeHelp ? Theme.primary : Theme.outlineVariant

                        StyledText {
                            anchors.centerIn: parent
                            text: "i"
                            font.pixelSize: Theme.fontSizeSmall - 1
                            font.weight: Font.Bold
                            color: wakeCard.showWakeHelp ? Theme.primaryText : Theme.surfaceText
                        }
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: wakeCard.showWakeHelp = !wakeCard.showWakeHelp
                        }
                    }
                }

                StyledRect {
                    visible: wakeCard.showWakeHelp
                    width: parent.width
                    height: wakeHelpText.implicitHeight + Theme.spacingM * 2
                    radius: Theme.cornerRadius - Theme.spacingXXS
                    color: Theme.surfaceContainer
                    border.width: 1
                    border.color: Theme.withAlpha(Theme.primary, 0.45)

                    TextEdit {
                        id: wakeHelpText
                        x: Theme.spacingM
                        y: Theme.spacingM
                        width: parent.width - Theme.spacingM * 2
                        readOnly: true
                        selectByMouse: true
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall - 1
                        color: Theme.surfaceText
                        text: I18n.t(root.uiLanguage, "settings.wake.help")
                    }
                }

                ToggleSetting {
                    id: wakeEnabledToggle
                    settingKey: "wakeEnabled"
                    label: I18n.t(root.uiLanguage, "settings.wakeEnabled.label")
                    description: I18n.t(root.uiLanguage, "settings.wakeEnabled.desc")
                    defaultValue: false
                    onValueChanged: {
                        if (value) root.refreshWakeStatus();
                    }
                }

                Column {
                    width: parent.width
                    spacing: Theme.spacingM
                    visible: wakeEnabledToggle.value

                    StyledRect {
                        id: wakeStatusBox
                        width: parent.width
                        height: wakeStatusRow.implicitHeight + Theme.spacingS * 2
                        radius: Theme.cornerRadius - Theme.spacingXXS
                        color: Theme.surfaceContainerHighest

                        readonly property bool wakeReady: !!(root.wakeStatusInfo && root.wakeStatusInfo.model_installed && root.wakeStatusInfo.vosk_installed)

                        RowLayout {
                            id: wakeStatusRow
                            anchors.fill: parent
                            anchors.margins: Theme.spacingS
                            spacing: Theme.spacingS

                            Rectangle {
                                width: 8; height: 8; radius: 4
                                Layout.alignment: Qt.AlignVCenter
                                color: !root.wakeStatusInfo ? Theme.surfaceVariantText
                                    : (wakeStatusBox.wakeReady ? "#22c55e" : "#f59e0b")
                            }

                            StyledText {
                                Layout.fillWidth: true
                                Layout.alignment: Qt.AlignVCenter
                                wrapMode: Text.WordWrap
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceText
                                text: {
                                    if (!root.wakeStatusInfo)
                                        return I18n.t(root.uiLanguage, "settings.wakeStatus.checking");
                                    if (!root.wakeStatusInfo.vosk_installed)
                                        return I18n.t(root.uiLanguage, "settings.wakeStatus.missingVosk");
                                    if (!root.wakeStatusInfo.model_installed)
                                        return I18n.t(root.uiLanguage, "settings.wakeStatus.missingModel");
                                    var dir = String(root.wakeStatusInfo.model_dir || "");
                                    var base = dir.split("/").pop() || "vosk-model-small-ru-0.22";
                                    return I18n.t(root.uiLanguage, "settings.wakeStatus.ready", { model: base });
                                }
                            }
                        }
                    }

                    StringSetting {
                        settingKey: "wakePhrases"
                        label: I18n.t(root.uiLanguage, "settings.wakePhrases.label")
                        description: I18n.t(root.uiLanguage, "settings.wakePhrases.desc")
                        placeholder: I18n.t(root.uiLanguage, "settings.wakePhrases.placeholder")
                        defaultValue: "привет джарвис, эй джарвис, слыш джарвис"
                    }

                    ToggleSetting {
                        id: wakeChimeToggle
                        settingKey: "wakeChime"
                        label: I18n.t(root.uiLanguage, "settings.wakeChime.label")
                        description: I18n.t(root.uiLanguage, "settings.wakeChime.desc")
                        defaultValue: true
                    }

                    RowLayout {
                        width: parent.width
                        spacing: Theme.spacingM
                        visible: wakeChimeToggle.value
                        DankButton {
                            text: I18n.t(root.uiLanguage, "settings.wakeChime.test")
                            onClicked: {
                                wakeChimeTestProc.running = false;
                                wakeChimeTestProc.running = true;
                            }
                        }
                    }

                    StringSetting {
                        settingKey: "wakeToggleHotkey"
                        label: I18n.t(root.uiLanguage, "settings.wakeHotkey.label")
                        description: I18n.t(root.uiLanguage, "settings.wakeHotkey.desc")
                        placeholder: I18n.t(root.uiLanguage, "settings.wakeHotkey.placeholder")
                        defaultValue: ""
                    }
                }
            }
        }

        StyledRect {
            width: parent.width
            height: mcpCol.implicitHeight + Theme.spacingL * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHigh

            Column {
                id: mcpCol
                x: Theme.spacingL
                y: Theme.spacingL
                width: parent.width - Theme.spacingL * 2
                spacing: Theme.spacingM

                RowLayout {
                    width: parent.width
                    spacing: Theme.spacingM

                    StyledText {
                        text: I18n.t(root.uiLanguage, "settings.section.mcp")
                        font.pixelSize: Theme.fontSizeMedium
                        font.weight: Font.Bold
                        color: Theme.surfaceText
                        Layout.fillWidth: true
                    }

                    DankButton {
                        text: I18n.t(root.uiLanguage, "settings.mcp.reload")
                        onClicked: root.reloadMcpServers()
                    }
                }

                StyledText {
                    width: parent.width
                    text: I18n.t(root.uiLanguage, "settings.mcp.desc")
                    font.pixelSize: Theme.fontSizeSmall
                    color: Theme.surfaceVariantText
                    wrapMode: Text.WordWrap
                }

                StyledText {
                    visible: root.mcpLoadError !== ""
                    width: parent.width
                    text: I18n.t(root.uiLanguage, "settings.mcp.error") + " " + root.mcpLoadError
                    font.pixelSize: Theme.fontSizeSmall
                    color: Theme.error
                    wrapMode: Text.WordWrap
                }

                StyledText {
                    visible: root.mcpLoadError === "" && root.mcpServersList.length === 0
                    width: parent.width
                    text: I18n.t(root.uiLanguage, "settings.mcp.empty")
                    font.pixelSize: Theme.fontSizeSmall
                    color: Theme.surfaceVariantText
                    wrapMode: Text.WordWrap
                }

                Repeater {
                    model: root.mcpServersList
                    delegate: StyledRect {
                        required property var modelData
                        width: mcpCol.width
                        height: mcpRow.implicitHeight + Theme.spacingS * 2
                        radius: Theme.cornerRadius - Theme.spacingXXS
                        color: Theme.surfaceContainerHighest

                        RowLayout {
                            id: mcpRow
                            anchors.fill: parent
                            anchors.margins: Theme.spacingS
                            spacing: Theme.spacingM

                            Column {
                                Layout.fillWidth: true
                                Layout.alignment: Qt.AlignVCenter
                                spacing: 2

                                Row {
                                    spacing: Theme.spacingS
                                    StyledText {
                                        text: modelData.id || ""
                                        font.pixelSize: Theme.fontSizeSmall
                                        font.weight: Font.DemiBold
                                        color: Theme.surfaceText
                                        anchors.verticalCenter: parent.verticalCenter
                                    }
                                    StyledRect {
                                        visible: !!modelData.has_env
                                        width: envLbl.implicitWidth + Theme.spacingS
                                        height: envLbl.implicitHeight + 2
                                        radius: height / 2
                                        color: Theme.surfaceVariant
                                        anchors.verticalCenter: parent.verticalCenter
                                        StyledText {
                                            id: envLbl
                                            anchors.centerIn: parent
                                            text: I18n.t(root.uiLanguage, "settings.mcp.envBadge")
                                            font.pixelSize: Theme.fontSizeSmall - 2
                                            color: Theme.surfaceVariantText
                                        }
                                    }
                                }

                                StyledText {
                                    width: parent.width
                                    text: (modelData.command || "") + (Array.isArray(modelData.args) && modelData.args.length > 0 ? " " + modelData.args.join(" ") : "")
                                    font.pixelSize: Theme.fontSizeSmall - 1
                                    color: Theme.surfaceVariantText
                                    elide: Text.ElideRight
                                }
                            }

                            DToggle {
                                checked: !!modelData.enabled
                                Layout.alignment: Qt.AlignVCenter
                                onToggled: isChecked => root.toggleMcpServer(modelData.id, isChecked)
                            }
                        }
                    }
                }
            }
        }

        StyledRect {
            id: messengersCard
            width: parent.width
            height: msgCol.implicitHeight + Theme.spacingL * 2
            radius: Theme.cornerRadius
            color: Theme.surfaceContainerHigh

            readonly property string cfgScript: decodeURIComponent(String(Qt.resolvedUrl("channels/config.py")).replace(/^file:\/\//, ""))
            readonly property string authScript: decodeURIComponent(String(Qt.resolvedUrl("channels/auth_cli.py")).replace(/^file:\/\//, ""))
            readonly property string venvPy: (Quickshell.env("HOME") || "") + "/.local/share/dms-ai-agent/channels-venv/bin/python"

            property var statusObj: null
            property var cfgObj: (statusObj && statusObj.config) ? statusObj.config : ({})
            property bool serviceActive: !!(statusObj && statusObj.serviceActive)
            property bool venvReady: !!(statusObj && statusObj.venvReady)
            property var pendingSends: (statusObj && Array.isArray(statusObj.pendingSends)) ? statusObj.pendingSends : []
            property var qrFiles: (statusObj && statusObj.qrFiles) ? statusObj.qrFiles : ({})
            property var sessionFiles: (statusObj && statusObj.sessionFiles) ? statusObj.sessionFiles : ({})
            property var chatCounts: (statusObj && statusObj.chatCounts) ? statusObj.chatCounts : ({})
            property string activeQrPlatform: ""
            property string feedbackText: ""
            property bool showTgHelp: false
            property bool showMaxHelp: false
            property bool showWaHelp: false

            function refreshStatus() {
                if (chStatusProc.running)
                    return;
                chStatusProc.running = true;
            }

            function setField(section, key, val) {
                chActionProc.command = ["python3", cfgScript, "set-field", section, key, JSON.stringify(val)];
                chActionProc.running = true;
            }

            function saveSecret(section, key, secretValue) {
                if (!secretValue || !secretValue.trim())
                    return;
                chSecretProc.pendingSecret = secretValue.trim();
                chSecretProc.command = ["python3", cfgScript, "set-secret", section, key];
                chSecretProc.stdinEnabled = true;
                chSecretProc.running = true;
            }

            function runService(action) {
                chActionProc.command = ["python3", cfgScript, "service", action];
                chActionProc.running = true;
            }

            function handlePending(action, reqId) {
                chActionProc.command = ["python3", cfgScript, action, String(reqId)];
                chActionProc.running = true;
            }

            function startQrLink(platform) {
                if (chQrProc.running)
                    chQrProc.running = false;
                activeQrPlatform = platform;
                chQrProc.command = [venvPy, authScript, platform + "-qr"];
                chQrProc.running = true;
                qrPollTimer.restart();
            }

            Component.onCompleted: Qt.callLater(refreshStatus)

            Timer {
                id: qrPollTimer
                interval: 2000
                repeat: true
                running: messengersCard.activeQrPlatform !== "" || messengersCard.pendingSends.length > 0
                onTriggered: messengersCard.refreshStatus()
            }

            Process {
                id: chStatusProc
                command: ["python3", messengersCard.cfgScript, "status"]
                stdout: StdioCollector {
                    onStreamFinished: {
                        try {
                            const parsed = JSON.parse(String(text).trim());
                            messengersCard.statusObj = parsed;
                            const tg = (parsed.config && parsed.config.telegram) ? parsed.config.telegram : {};
                            const mx = (parsed.config && parsed.config.max) ? parsed.config.max : {};
                            const wa = (parsed.config && parsed.config.whatsapp) ? parsed.config.whatsapp : {};
                            if (!tgAllowedField.activeFocus)
                                tgAllowedField.text = Array.isArray(tg.allowedUserIds) ? tg.allowedUserIds.join(", ") : "";
                            if (!tgApiIdField.activeFocus)
                                tgApiIdField.text = String(tg.apiId || "");
                            if (!maxGroupField.activeFocus)
                                maxGroupField.text = String(mx.remoteChatName || "Джарвис");
                            if (!waGroupField.activeFocus)
                                waGroupField.text = String(wa.remoteChatName || "Джарвис");
                        } catch (e) {}
                    }
                }
            }

            Process {
                id: chActionProc
                onExited: {
                    messengersCard.feedbackText = I18n.t(root.uiLanguage, "settings.messengers.saved");
                    messengersCard.refreshStatus();
                }
            }

            Process {
                id: chSecretProc
                property string pendingSecret: ""
                stdinEnabled: true
                onStarted: {
                    write(pendingSecret + "\n");
                    stdinEnabled = false;
                    pendingSecret = "";
                }
                onExited: {
                    messengersCard.feedbackText = I18n.t(root.uiLanguage, "settings.messengers.saved");
                    messengersCard.refreshStatus();
                }
            }

            Process {
                id: chQrProc
                onExited: {
                    messengersCard.activeQrPlatform = "";
                    messengersCard.refreshStatus();
                }
            }

            Column {
                id: msgCol
                x: Theme.spacingL
                y: Theme.spacingL
                width: parent.width - Theme.spacingL * 2
                spacing: Theme.spacingM

                RowLayout {
                    width: parent.width
                    spacing: Theme.spacingS

                    Rectangle {
                        width: 10
                        height: 10
                        radius: 5
                        Layout.alignment: Qt.AlignVCenter
                        color: messengersCard.serviceActive ? "#22c55e" : Theme.surfaceVariantText
                    }

                    StyledText {
                        text: I18n.t(root.uiLanguage, "settings.section.messengers")
                        font.pixelSize: Theme.fontSizeMedium
                        font.weight: Font.Bold
                        color: Theme.surfaceText
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                    }

                    DankButton {
                        text: I18n.t(root.uiLanguage, "settings.messengers.refresh")
                        onClicked: messengersCard.refreshStatus()
                    }
                }

                StyledText {
                    width: parent.width
                    text: I18n.t(root.uiLanguage, "settings.messengers.desc")
                    font.pixelSize: Theme.fontSizeSmall
                    color: Theme.surfaceVariantText
                    wrapMode: Text.WordWrap
                }

                StyledText {
                    visible: messengersCard.statusObj !== null && !messengersCard.venvReady
                    width: parent.width
                    text: I18n.t(root.uiLanguage, "settings.messengers.venvMissing")
                    font.pixelSize: Theme.fontSizeSmall
                    color: "#f59e0b"
                    wrapMode: Text.WordWrap
                }

                Flow {
                    width: parent.width
                    spacing: Theme.spacingS

                    StyledText {
                        text: messengersCard.serviceActive
                              ? I18n.t(root.uiLanguage, "settings.messengers.serviceRunning")
                              : I18n.t(root.uiLanguage, "settings.messengers.serviceStopped")
                        font.pixelSize: Theme.fontSizeSmall
                        color: messengersCard.serviceActive ? "#22c55e" : Theme.surfaceVariantText
                        height: svcStartBtn.implicitHeight
                        verticalAlignment: Text.AlignVCenter
                    }

                    DankButton {
                        id: svcStartBtn
                        text: messengersCard.serviceActive
                              ? I18n.t(root.uiLanguage, "settings.messengers.serviceStop")
                              : I18n.t(root.uiLanguage, "settings.messengers.serviceStart")
                        onClicked: messengersCard.runService(messengersCard.serviceActive ? "stop" : "start")
                    }

                    DankButton {
                        visible: messengersCard.serviceActive
                        text: I18n.t(root.uiLanguage, "settings.messengers.serviceRestart")
                        onClicked: messengersCard.runService("restart")
                    }
                }

                // Default provider & voice reply controls
                Flow {
                    width: parent.width
                    spacing: Theme.spacingS

                    StyledText {
                        text: I18n.t(root.uiLanguage, "settings.messengers.provider") + ":"
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.surfaceText
                        height: 30
                        verticalAlignment: Text.AlignVCenter
                    }

                    Repeater {
                        model: ["agy", "claude", "ollama"]
                        delegate: DankButton {
                            required property string modelData
                            readonly property bool isCurrent: String(messengersCard.cfgObj.provider || "agy") === modelData
                            text: isCurrent ? ("• " + modelData) : modelData
                            onClicked: messengersCard.setField("_", "provider", modelData)
                        }
                    }
                }

                RowLayout {
                    width: parent.width
                    spacing: Theme.spacingM

                    StyledText {
                        text: I18n.t(root.uiLanguage, "settings.messengers.voiceReply")
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.surfaceText
                        Layout.fillWidth: true
                        wrapMode: Text.WordWrap
                    }

                    DToggle {
                        checked: !!messengersCard.cfgObj.voiceReply
                        onToggled: isChecked => messengersCard.setField("_", "voiceReply", isChecked)
                    }
                }

                // Pending outbound confirmations (hard safety gate)
                StyledRect {
                    visible: messengersCard.pendingSends.length > 0
                    width: parent.width
                    height: pendingCol.implicitHeight + Theme.spacingM * 2
                    radius: Theme.cornerRadius - Theme.spacingXXS
                    color: Theme.surfaceContainerHighest
                    border.width: 1
                    border.color: "#f59e0b"

                    Column {
                        id: pendingCol
                        x: Theme.spacingM
                        y: Theme.spacingM
                        width: parent.width - Theme.spacingM * 2
                        spacing: Theme.spacingS

                        StyledText {
                            text: I18n.t(root.uiLanguage, "settings.messengers.pendingTitle")
                            font.pixelSize: Theme.fontSizeSmall
                            font.weight: Font.Bold
                            color: "#f59e0b"
                        }

                        Repeater {
                            model: messengersCard.pendingSends
                            delegate: Column {
                                required property var modelData
                                width: pendingCol.width
                                spacing: 4

                                StyledText {
                                    width: parent.width
                                    text: "[" + String(modelData.platform || "") + "] → " + String(modelData.chat_title || modelData.chat_id || "")
                                    font.pixelSize: Theme.fontSizeSmall
                                    font.weight: Font.DemiBold
                                    color: Theme.surfaceText
                                    wrapMode: Text.WordWrap
                                }
                                StyledText {
                                    width: parent.width
                                    text: String(modelData.text || "")
                                    font.pixelSize: Theme.fontSizeSmall
                                    color: Theme.surfaceVariantText
                                    wrapMode: Text.WordWrap
                                }
                                Row {
                                    spacing: Theme.spacingS
                                    DankButton {
                                        text: I18n.t(root.uiLanguage, "settings.messengers.approve")
                                        onClicked: messengersCard.handlePending("approve-send", modelData.id)
                                    }
                                    DankButton {
                                        text: I18n.t(root.uiLanguage, "settings.messengers.cancel")
                                        onClicked: messengersCard.handlePending("cancel-send", modelData.id)
                                    }
                                }
                            }
                        }
                    }
                }

                // 1. Telegram subcard
                StyledRect {
                    width: parent.width
                    height: tgCol.implicitHeight + Theme.spacingM * 2
                    radius: Theme.cornerRadius - Theme.spacingXXS
                    color: Theme.surfaceContainerHighest

                    Column {
                        id: tgCol
                        x: Theme.spacingM
                        y: Theme.spacingM
                        width: parent.width - Theme.spacingM * 2
                        spacing: Theme.spacingS

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS

                            StyledText {
                                text: I18n.t(root.uiLanguage, "settings.messengers.tg.title")
                                font.pixelSize: Theme.fontSizeSmall
                                font.weight: Font.Bold
                                color: Theme.surfaceText
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                            }

                            StyledRect {
                                width: 22
                                height: 22
                                radius: 11
                                Layout.alignment: Qt.AlignVCenter
                                color: messengersCard.showTgHelp ? Theme.primary : Theme.surfaceContainer
                                border.width: 1
                                border.color: messengersCard.showTgHelp ? Theme.primary : Theme.outlineVariant

                                StyledText {
                                    anchors.centerIn: parent
                                    text: "i"
                                    font.pixelSize: Theme.fontSizeSmall - 1
                                    font.weight: Font.Bold
                                    color: messengersCard.showTgHelp ? Theme.primaryText : Theme.surfaceText
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: messengersCard.showTgHelp = !messengersCard.showTgHelp
                                }
                            }

                            DToggle {
                                checked: !!(messengersCard.cfgObj.telegram && messengersCard.cfgObj.telegram.enabled)
                                onToggled: isChecked => messengersCard.setField("telegram", "enabled", isChecked)
                            }
                        }

                        StyledRect {
                            visible: messengersCard.showTgHelp
                            width: parent.width
                            height: tgHelpText.implicitHeight + Theme.spacingM * 2
                            radius: Theme.cornerRadius - Theme.spacingXXS
                            color: Theme.surfaceContainer
                            border.width: 1
                            border.color: Theme.withAlpha(Theme.primary, 0.45)

                            TextEdit {
                                id: tgHelpText
                                x: Theme.spacingM
                                y: Theme.spacingM
                                width: parent.width - Theme.spacingM * 2
                                readOnly: true
                                selectByMouse: true
                                wrapMode: Text.WordWrap
                                font.pixelSize: Theme.fontSizeSmall - 1
                                color: Theme.surfaceText
                                text: I18n.t(root.uiLanguage, "settings.messengers.tg.help")
                            }
                        }

                        StyledText {
                            width: parent.width
                            text: I18n.t(root.uiLanguage, "settings.messengers.tg.desc")
                            font.pixelSize: Theme.fontSizeSmall - 1
                            color: Theme.surfaceVariantText
                            wrapMode: Text.WordWrap
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS

                            DankTextField {
                                id: tgTokenField
                                Layout.fillWidth: true
                                showPasswordToggle: true
                                echoMode: TextInput.Password
                                placeholderText: (messengersCard.cfgObj.telegram && messengersCard.cfgObj.telegram.hasBotToken)
                                                 ? I18n.t(root.uiLanguage, "settings.messengers.tg.tokenSaved")
                                                 : I18n.t(root.uiLanguage, "settings.messengers.tg.tokenPlaceholder")
                            }

                            DankButton {
                                text: I18n.t(root.uiLanguage, "settings.messengers.save")
                                onClicked: {
                                    if (!tgTokenField.text.trim()) return;
                                    messengersCard.saveSecret("telegram", "botToken", tgTokenField.text);
                                    tgTokenField.text = "";
                                }
                            }
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS

                            DankTextField {
                                id: tgAllowedField
                                Layout.fillWidth: true
                                placeholderText: I18n.t(root.uiLanguage, "settings.messengers.tg.allowedPlaceholder")
                            }

                            DankButton {
                                text: I18n.t(root.uiLanguage, "settings.messengers.save")
                                onClicked: {
                                    const raw = tgAllowedField.text.split(",");
                                    const ids = [];
                                    for (let i = 0; i < raw.length; i++) {
                                        const s = raw[i].trim();
                                        if (s) {
                                            const n = parseInt(s, 10);
                                            ids.push(isNaN(n) ? s : n);
                                        }
                                    }
                                    messengersCard.setField("telegram", "allowedUserIds", ids);
                                }
                            }
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS

                            DankTextField {
                                id: tgApiIdField
                                Layout.fillWidth: true
                                placeholderText: I18n.t(root.uiLanguage, "settings.messengers.tg.apiId")
                            }

                            DankButton {
                                text: I18n.t(root.uiLanguage, "settings.messengers.save")
                                onClicked: messengersCard.setField("telegram", "apiId", tgApiIdField.text.trim())
                            }
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS

                            DankTextField {
                                id: tgApiHashField
                                Layout.fillWidth: true
                                showPasswordToggle: true
                                echoMode: TextInput.Password
                                placeholderText: (messengersCard.cfgObj.telegram && messengersCard.cfgObj.telegram.hasApiHash)
                                                 ? I18n.t(root.uiLanguage, "settings.messengers.tg.apiHashSaved")
                                                 : I18n.t(root.uiLanguage, "settings.messengers.tg.apiHashPlaceholder")
                            }

                            DankButton {
                                text: I18n.t(root.uiLanguage, "settings.messengers.save")
                                onClicked: {
                                    if (!tgApiHashField.text.trim()) return;
                                    messengersCard.saveSecret("telegram", "apiHash", tgApiHashField.text);
                                    tgApiHashField.text = "";
                                }
                            }
                        }

                        Flow {
                            width: parent.width
                            spacing: Theme.spacingS

                            DankButton {
                                text: messengersCard.activeQrPlatform === "telegram"
                                      ? I18n.t(root.uiLanguage, "settings.messengers.linkingQr")
                                      : I18n.t(root.uiLanguage, "settings.messengers.linkQr")
                                enabled: messengersCard.venvReady
                                         && !!(messengersCard.cfgObj.telegram
                                               && messengersCard.cfgObj.telegram.apiId
                                               && messengersCard.cfgObj.telegram.hasApiHash)
                                onClicked: messengersCard.startQrLink("telegram")
                            }

                            StyledText {
                                font.pixelSize: Theme.fontSizeSmall - 1
                                color: Theme.surfaceVariantText
                                height: 30
                                verticalAlignment: Text.AlignVCenter
                                text: (messengersCard.sessionFiles.telegramUser
                                       ? I18n.t(root.uiLanguage, "settings.messengers.linked")
                                       : I18n.t(root.uiLanguage, "settings.messengers.notLinked"))
                                      + " • "
                                      + I18n.t(root.uiLanguage, "settings.messengers.indexedChats", { n: messengersCard.chatCounts.telegram || 0 })
                            }
                        }

                        Column {
                            visible: !!(messengersCard.qrFiles && messengersCard.qrFiles.telegram)
                            width: parent.width
                            spacing: Theme.spacingXS

                            StyledText {
                                width: parent.width
                                text: I18n.t(root.uiLanguage, "settings.messengers.qrHint")
                                font.pixelSize: Theme.fontSizeSmall - 1
                                color: Theme.surfaceVariantText
                                wrapMode: Text.WordWrap
                            }

                            Rectangle {
                                width: 196
                                height: 196
                                radius: Theme.cornerRadius
                                color: "#ffffff"
                                Image {
                                    anchors.fill: parent
                                    anchors.margins: 8
                                    cache: false
                                    fillMode: Image.PreserveAspectFit
                                    source: (messengersCard.qrFiles && messengersCard.qrFiles.telegram)
                                            ? ("file://" + messengersCard.qrFiles.telegram.path + "?t=" + messengersCard.qrFiles.telegram.mtime)
                                            : ""
                                }
                            }
                        }
                    }
                }

                // 2. MAX subcard
                StyledRect {
                    width: parent.width
                    height: maxCol.implicitHeight + Theme.spacingM * 2
                    radius: Theme.cornerRadius - Theme.spacingXXS
                    color: Theme.surfaceContainerHighest

                    Column {
                        id: maxCol
                        x: Theme.spacingM
                        y: Theme.spacingM
                        width: parent.width - Theme.spacingM * 2
                        spacing: Theme.spacingS

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS

                            StyledText {
                                text: I18n.t(root.uiLanguage, "settings.messengers.max.title")
                                font.pixelSize: Theme.fontSizeSmall
                                font.weight: Font.Bold
                                color: Theme.surfaceText
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                            }

                            StyledRect {
                                width: 22
                                height: 22
                                radius: 11
                                Layout.alignment: Qt.AlignVCenter
                                color: messengersCard.showMaxHelp ? Theme.primary : Theme.surfaceContainer
                                border.width: 1
                                border.color: messengersCard.showMaxHelp ? Theme.primary : Theme.outlineVariant

                                StyledText {
                                    anchors.centerIn: parent
                                    text: "i"
                                    font.pixelSize: Theme.fontSizeSmall - 1
                                    font.weight: Font.Bold
                                    color: messengersCard.showMaxHelp ? Theme.primaryText : Theme.surfaceText
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: messengersCard.showMaxHelp = !messengersCard.showMaxHelp
                                }
                            }

                            DToggle {
                                checked: !!(messengersCard.cfgObj.max && messengersCard.cfgObj.max.enabled)
                                onToggled: isChecked => messengersCard.setField("max", "enabled", isChecked)
                            }
                        }

                        StyledRect {
                            visible: messengersCard.showMaxHelp
                            width: parent.width
                            height: maxHelpText.implicitHeight + Theme.spacingM * 2
                            radius: Theme.cornerRadius - Theme.spacingXXS
                            color: Theme.surfaceContainer
                            border.width: 1
                            border.color: Theme.withAlpha(Theme.primary, 0.45)

                            TextEdit {
                                id: maxHelpText
                                x: Theme.spacingM
                                y: Theme.spacingM
                                width: parent.width - Theme.spacingM * 2
                                readOnly: true
                                selectByMouse: true
                                wrapMode: Text.WordWrap
                                font.pixelSize: Theme.fontSizeSmall - 1
                                color: Theme.surfaceText
                                text: I18n.t(root.uiLanguage, "settings.messengers.max.help")
                            }
                        }

                        StyledText {
                            width: parent.width
                            text: I18n.t(root.uiLanguage, "settings.messengers.max.desc")
                            font.pixelSize: Theme.fontSizeSmall - 1
                            color: Theme.surfaceVariantText
                            wrapMode: Text.WordWrap
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingM
                            StyledText {
                                text: I18n.t(root.uiLanguage, "settings.messengers.mcpToggle")
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceText
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                            }
                            DToggle {
                                checked: !!(messengersCard.cfgObj.max && messengersCard.cfgObj.max.mcpEnabled)
                                onToggled: isChecked => messengersCard.setField("max", "mcpEnabled", isChecked)
                            }
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingM
                            StyledText {
                                text: I18n.t(root.uiLanguage, "settings.messengers.remoteToggle")
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceText
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                            }
                            DToggle {
                                checked: !!(messengersCard.cfgObj.max && messengersCard.cfgObj.max.remoteEnabled)
                                onToggled: isChecked => messengersCard.setField("max", "remoteEnabled", isChecked)
                            }
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS
                            visible: !!(messengersCard.cfgObj.max && messengersCard.cfgObj.max.remoteEnabled)

                            DankTextField {
                                id: maxGroupField
                                Layout.fillWidth: true
                                placeholderText: I18n.t(root.uiLanguage, "settings.messengers.remoteChatName")
                            }

                            DankButton {
                                text: I18n.t(root.uiLanguage, "settings.messengers.save")
                                onClicked: messengersCard.setField("max", "remoteChatName", maxGroupField.text.trim() || "Джарвис")
                            }
                        }

                        Flow {
                            width: parent.width
                            spacing: Theme.spacingS

                            DankButton {
                                text: messengersCard.activeQrPlatform === "max"
                                      ? I18n.t(root.uiLanguage, "settings.messengers.linkingQr")
                                      : I18n.t(root.uiLanguage, "settings.messengers.linkQr")
                                enabled: messengersCard.venvReady
                                onClicked: messengersCard.startQrLink("max")
                            }

                            StyledText {
                                font.pixelSize: Theme.fontSizeSmall - 1
                                color: Theme.surfaceVariantText
                                height: 30
                                verticalAlignment: Text.AlignVCenter
                                text: (messengersCard.sessionFiles.max
                                       ? I18n.t(root.uiLanguage, "settings.messengers.linked")
                                       : I18n.t(root.uiLanguage, "settings.messengers.notLinked"))
                                      + " • "
                                      + I18n.t(root.uiLanguage, "settings.messengers.indexedChats", { n: messengersCard.chatCounts.max || 0 })
                            }
                        }

                        Column {
                            visible: !!(messengersCard.qrFiles && messengersCard.qrFiles.max)
                            width: parent.width
                            spacing: Theme.spacingXS

                            StyledText {
                                width: parent.width
                                text: I18n.t(root.uiLanguage, "settings.messengers.qrHint")
                                font.pixelSize: Theme.fontSizeSmall - 1
                                color: Theme.surfaceVariantText
                                wrapMode: Text.WordWrap
                            }

                            Rectangle {
                                width: 196
                                height: 196
                                radius: Theme.cornerRadius
                                color: "#ffffff"
                                Image {
                                    anchors.fill: parent
                                    anchors.margins: 8
                                    cache: false
                                    fillMode: Image.PreserveAspectFit
                                    source: (messengersCard.qrFiles && messengersCard.qrFiles.max)
                                            ? ("file://" + messengersCard.qrFiles.max.path + "?t=" + messengersCard.qrFiles.max.mtime)
                                            : ""
                                }
                            }
                        }
                    }
                }

                // 3. WhatsApp subcard
                StyledRect {
                    width: parent.width
                    height: waCol.implicitHeight + Theme.spacingM * 2
                    radius: Theme.cornerRadius - Theme.spacingXXS
                    color: Theme.surfaceContainerHighest

                    Column {
                        id: waCol
                        x: Theme.spacingM
                        y: Theme.spacingM
                        width: parent.width - Theme.spacingM * 2
                        spacing: Theme.spacingS

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS

                            StyledText {
                                text: I18n.t(root.uiLanguage, "settings.messengers.wa.title")
                                font.pixelSize: Theme.fontSizeSmall
                                font.weight: Font.Bold
                                color: Theme.surfaceText
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                            }

                            StyledRect {
                                width: 22
                                height: 22
                                radius: 11
                                Layout.alignment: Qt.AlignVCenter
                                color: messengersCard.showWaHelp ? Theme.primary : Theme.surfaceContainer
                                border.width: 1
                                border.color: messengersCard.showWaHelp ? Theme.primary : Theme.outlineVariant

                                StyledText {
                                    anchors.centerIn: parent
                                    text: "i"
                                    font.pixelSize: Theme.fontSizeSmall - 1
                                    font.weight: Font.Bold
                                    color: messengersCard.showWaHelp ? Theme.primaryText : Theme.surfaceText
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: messengersCard.showWaHelp = !messengersCard.showWaHelp
                                }
                            }

                            DToggle {
                                checked: !!(messengersCard.cfgObj.whatsapp && messengersCard.cfgObj.whatsapp.enabled)
                                onToggled: isChecked => messengersCard.setField("whatsapp", "enabled", isChecked)
                            }
                        }

                        StyledRect {
                            visible: messengersCard.showWaHelp
                            width: parent.width
                            height: waHelpText.implicitHeight + Theme.spacingM * 2
                            radius: Theme.cornerRadius - Theme.spacingXXS
                            color: Theme.surfaceContainer
                            border.width: 1
                            border.color: Theme.withAlpha(Theme.primary, 0.45)

                            TextEdit {
                                id: waHelpText
                                x: Theme.spacingM
                                y: Theme.spacingM
                                width: parent.width - Theme.spacingM * 2
                                readOnly: true
                                selectByMouse: true
                                wrapMode: Text.WordWrap
                                font.pixelSize: Theme.fontSizeSmall - 1
                                color: Theme.surfaceText
                                text: I18n.t(root.uiLanguage, "settings.messengers.wa.help")
                            }
                        }

                        StyledText {
                            width: parent.width
                            text: I18n.t(root.uiLanguage, "settings.messengers.wa.desc")
                            font.pixelSize: Theme.fontSizeSmall - 1
                            color: Theme.surfaceVariantText
                            wrapMode: Text.WordWrap
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingM
                            StyledText {
                                text: I18n.t(root.uiLanguage, "settings.messengers.mcpToggle")
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceText
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                            }
                            DToggle {
                                checked: !!(messengersCard.cfgObj.whatsapp && messengersCard.cfgObj.whatsapp.mcpEnabled)
                                onToggled: isChecked => messengersCard.setField("whatsapp", "mcpEnabled", isChecked)
                            }
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingM
                            StyledText {
                                text: I18n.t(root.uiLanguage, "settings.messengers.remoteToggle")
                                font.pixelSize: Theme.fontSizeSmall
                                color: Theme.surfaceText
                                Layout.fillWidth: true
                                wrapMode: Text.WordWrap
                            }
                            DToggle {
                                checked: !!(messengersCard.cfgObj.whatsapp && messengersCard.cfgObj.whatsapp.remoteEnabled)
                                onToggled: isChecked => messengersCard.setField("whatsapp", "remoteEnabled", isChecked)
                            }
                        }

                        RowLayout {
                            width: parent.width
                            spacing: Theme.spacingS
                            visible: !!(messengersCard.cfgObj.whatsapp && messengersCard.cfgObj.whatsapp.remoteEnabled)

                            DankTextField {
                                id: waGroupField
                                Layout.fillWidth: true
                                placeholderText: I18n.t(root.uiLanguage, "settings.messengers.remoteChatName")
                            }

                            DankButton {
                                text: I18n.t(root.uiLanguage, "settings.messengers.save")
                                onClicked: messengersCard.setField("whatsapp", "remoteChatName", waGroupField.text.trim() || "Джарвис")
                            }
                        }

                        Flow {
                            width: parent.width
                            spacing: Theme.spacingS

                            DankButton {
                                text: messengersCard.activeQrPlatform === "whatsapp"
                                      ? I18n.t(root.uiLanguage, "settings.messengers.linkingQr")
                                      : I18n.t(root.uiLanguage, "settings.messengers.linkQr")
                                enabled: messengersCard.venvReady
                                onClicked: messengersCard.startQrLink("whatsapp")
                            }

                            StyledText {
                                font.pixelSize: Theme.fontSizeSmall - 1
                                color: Theme.surfaceVariantText
                                height: 30
                                verticalAlignment: Text.AlignVCenter
                                text: (messengersCard.sessionFiles.whatsapp
                                       ? I18n.t(root.uiLanguage, "settings.messengers.linked")
                                       : I18n.t(root.uiLanguage, "settings.messengers.notLinked"))
                                      + " • "
                                      + I18n.t(root.uiLanguage, "settings.messengers.indexedChats", { n: messengersCard.chatCounts.whatsapp || 0 })
                            }
                        }

                        Column {
                            visible: !!(messengersCard.qrFiles && messengersCard.qrFiles.whatsapp)
                            width: parent.width
                            spacing: Theme.spacingXS

                            StyledText {
                                width: parent.width
                                text: I18n.t(root.uiLanguage, "settings.messengers.qrHint")
                                font.pixelSize: Theme.fontSizeSmall - 1
                                color: Theme.surfaceVariantText
                                wrapMode: Text.WordWrap
                            }

                            Rectangle {
                                width: 196
                                height: 196
                                radius: Theme.cornerRadius
                                color: "#ffffff"
                                Image {
                                    anchors.fill: parent
                                    anchors.margins: 8
                                    cache: false
                                    fillMode: Image.PreserveAspectFit
                                    source: (messengersCard.qrFiles && messengersCard.qrFiles.whatsapp)
                                            ? ("file://" + messengersCard.qrFiles.whatsapp.path + "?t=" + messengersCard.qrFiles.whatsapp.mtime)
                                            : ""
                                }
                            }
                        }
                    }
                }

                StyledText {
                    visible: messengersCard.feedbackText !== ""
                    width: parent.width
                    text: messengersCard.feedbackText
                    font.pixelSize: Theme.fontSizeSmall
                    color: Theme.surfaceVariantText
                }
            }
        }
    }
}
