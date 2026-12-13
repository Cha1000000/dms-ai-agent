import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Wayland
import Quickshell.Io
import qs.Common
import qs.Widgets
import qs.Modules.Plugins
import "providers.js" as Providers

PluginComponent {
    id: root

    layerNamespacePlugin: "dmsAgent"

    // Every bar gets its own instance, so the chat opens on the monitor of the
    // pill that was clicked. AgentService keeps only one panel visible at a time
    // and owns the IPC handler (a per-instance one would be registered twice).
    readonly property string screenName: parentScreen ? parentScreen.name : ""

    Connections {
        target: AgentService
        function onPanelRequested(name) {
            var mine = name === root.screenName || (name === "*" && AgentService.visibleScreen === "");
            if (mine) agentPanel.show();
            else if (agentPanel.isVisible) agentPanel.hide();
        }
        function onPanelHideRequested() {
            if (agentPanel.isVisible) agentPanel.hide();
        }
    }

    // "AI" in a square with sparkles; painted in the given color so it follows the theme.
    function aiIconSource(color) {
        var c = "rgb(" + Math.round(color.r * 255) + "," + Math.round(color.g * 255) + "," + Math.round(color.b * 255) + ")";
        var svg = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'>"
            + "<path d='M50,21 H26 A13,13 0 0 0 13,34 V77 A13,13 0 0 0 26,90 H67 A13,13 0 0 0 80,77 V49' fill='none' stroke='" + c + "' stroke-width='7.5'/>"
            + "<path fill='" + c + "' fill-rule='evenodd' d='"
            + "M28,76 L38.5,41 H46.5 L57,76 H49.8 L47.6,68.5 H37.4 L35.2,76 Z M39.2,62.5 H45.8 L42.5,50.5 Z "
            + "M62,41 H69 V76 H62 Z "
            + "M65,3 Q67.2,12.8 77,15 Q67.2,17.2 65,27 Q62.8,17.2 53,15 Q62.8,12.8 65,3Z "
            + "M89,5.5 Q90,10 94.5,11 Q90,12 89,16.5 Q88,12 83.5,11 Q88,10 89,5.5Z "
            + "M85,25.5 Q86.5,32.5 93.5,34 Q86.5,35.5 85,42.5 Q83.5,35.5 76.5,34 Q83.5,32.5 85,25.5Z"
            + "'/></svg>";
        return "data:image/svg+xml;utf8," + encodeURIComponent(svg);
    }

    // Chat position is picked with the buttons in the chat itself, not in the
    // settings window, so it lives in plugin state rather than plugin data.
    // Loaded once: both instances share the singleton that holds it.
    // pluginService and pluginId are still empty while Component.onCompleted runs
    // (the same way parentScreen is), so the load is driven by them arriving.
    function loadPanelPositions() {
        if (AgentService.positionsLoaded || !pluginService || !pluginId) return;
        AgentService.panelPositions = pluginService.loadPluginState(pluginId, "panelPositions", {}) || {};
        AgentService.positionsLoaded = true;
    }

    onPluginServiceChanged: loadPanelPositions()

    Connections {
        target: AgentService
        function onPanelPositionChanged(name, position) {
            // Only the instance whose monitor changed writes, so one click is one write.
            if (name !== root.screenName || !root.pluginService) return;
            root.pluginService.savePluginState(root.pluginId, "panelPositions", AgentService.panelPositions);
        }
    }

    // The size picked in the chat goes to the same setting the slider uses. Both
    // monitors' instances see the signal, so only one write is made, and a quick
    // series of wheel ticks becomes a single write.
    property int pendingFontSize: -1
    Timer {
        id: fontSizeSaveTimer
        interval: 400
        onTriggered: {
            if (!root.pluginService || root.pendingFontSize < 0) return;
            if (parseInt(root.pluginData.bubbleFontSize) !== root.pendingFontSize)
                root.pluginService.savePluginData(root.pluginId, "bubbleFontSize", root.pendingFontSize);
            root.pendingFontSize = -1;
        }
    }
    Connections {
        target: AgentService
        function onBubbleFontSizeChosen(size) {
            root.pendingFontSize = size;
            fontSizeSaveTimer.restart();
        }
        // Both monitors' instances get the signal; the second one finds the value
        // already stored and skips the write.
        function onSettingChosen(key, value) {
            if (!root.pluginService || JSON.stringify(root.pluginData[key]) === JSON.stringify(value)) return;
            root.pluginService.savePluginData(root.pluginId, key, value);
        }
    }

    function _clampInt(raw, fallback, lo, hi) {
        if (raw === undefined || raw === null || raw === "")
            return fallback;
        var n = Math.round(Number(raw));
        return isNaN(n) ? fallback : Math.max(lo, Math.min(hi, n));
    }

    onPluginDataChanged: {
        loadPanelPositions();
        if (!pluginData) return;
        // A provider switch takes its own saved model from the map; a model
        // edit for the same provider is the newer choice. providerModels goes
        // first: onClaudeModelChanged syncs the map and would rewrite it from
        // stale state otherwise.
        var savedModels = pluginData.providerModels || {};
        var savedPerms = pluginData.permissionModes || {};
        var savedProvider = pluginData.provider || "claude";
        var sameProvider = AgentService.providerId === savedProvider;
        AgentService.providerModels = savedModels;
        AgentService.permissionModes = savedPerms;
        AgentService.providerId = savedProvider;
        AgentService.claudeModel = (!sameProvider && savedModels[savedProvider] !== undefined)
                ? savedModels[savedProvider]
                : (pluginData.claudeModel || "haiku");
        AgentService.maxTokens = parseInt(pluginData.maxTokens) || 1024;
        AgentService.bubbleFontSize = _clampInt(pluginData.bubbleFontSize, AgentService.bubbleFontSizeDefault, AgentService.bubbleFontSizeMin, AgentService.bubbleFontSizeMax);
        AgentService.panelHeightPercent = _clampInt(pluginData.panelHeightPercent, 75, 40, 95);
        AgentService.backgroundOpacity = _clampInt(pluginData.backgroundOpacity, 100, 30, 100);
        AgentService.liquidGlass = pluginData.liquidGlass === true;
        AgentService.statusLineCollapsed = pluginData.statusLineCollapsed === true;
        AgentService.uiScale = _clampInt(pluginData.uiScale, 100, 80, 125);
        // The old "Extended Thinking" toggle did nothing but change the status text;
        // whoever had it on gets "high".
        // "" is a real choice (Auto), so only a missing key falls back.
        AgentService.effort = pluginData.effort !== undefined ? pluginData.effort : (pluginData.extendedThinking === true ? "high" : "");
        if (pluginData.systemPrompt) AgentService.systemPrompt = pluginData.systemPrompt;
        AgentService.pillLabel = pluginData.pillLabel || "Jarvis";
        AgentService.voiceModel = pluginData.voiceModel || "auto";
        AgentService.voiceLanguage = pluginData.voiceLanguage || "auto";
        AgentService.voiceVenv = pluginData.voiceVenv || "";
        AgentService.voiceDevice = pluginData.voiceDevice || "";
        AgentService.voiceWarmup = pluginData.voiceWarmup === true;
        AgentService.voiceMicMode = pluginData.voiceMicMode === "dialog" ? "dialog" : "dictate";
        AgentService.voiceDialogHotkey = pluginData.voiceDialogHotkey || "";
        AgentService.voiceSilenceStop = pluginData.voiceSilenceStop !== false;
        AgentService.voiceSilenceMs = _clampInt(pluginData.voiceSilenceMs, 1500, 800, 3000);
        AgentService.voiceFollowUp = pluginData.voiceFollowUp !== false;
        AgentService.ttsBackend = (pluginData.ttsBackend === "silero" || pluginData.ttsBackend === "piper" || pluginData.ttsBackend === "off" || pluginData.ttsBackend === "edge")
                ? pluginData.ttsBackend : "silero";
        AgentService.ttsAutoMode = (pluginData.ttsAutoMode === "always" || pluginData.ttsAutoMode === "manual" || pluginData.ttsAutoMode === "voice")
                ? pluginData.ttsAutoMode : "voice";
        AgentService.ttsSileroVoice = pluginData.ttsSileroVoice || "eugene";
        AgentService.ttsEdgeVoice = pluginData.ttsEdgeVoice || "ru-RU-DmitryNeural";
        AgentService.ttsPiperVoice = pluginData.ttsPiperVoice || "ru_RU-ruslan-medium";
        AgentService.ttsSpeedPercent = _clampInt(pluginData.ttsSpeedPercent, 100, 75, 150);
        AgentService.speechVenv = pluginData.speechVenv || "";
        AgentService.ttsMuted = pluginData.ttsMuted === true;
        AgentService.wakeEnabled = pluginData.wakeEnabled === true;
        AgentService.wakePhrases = pluginData.wakePhrases || "привет джарвис, эй джарвис, слыш джарвис";
        AgentService.wakeChime = pluginData.wakeChime !== false;
        AgentService.wakeToggleHotkey = pluginData.wakeToggleHotkey || "";
        AgentService.memoryEnabled = pluginData.memoryEnabled !== false;
        var recent = Array.isArray(pluginData.recentWorkDirs) ? pluginData.recentWorkDirs : [];
        // A directory chosen before the list existed still belongs in it.
        if (pluginData.workDir && recent.indexOf(pluginData.workDir) < 0) recent = [pluginData.workDir].concat(recent);
        AgentService.recentWorkDirs = recent;
        AgentService.setWorkDir(pluginData.workDir || "");
        // The map wins over the single key: the key may still hold the mode of
        // another provider (it is rewritten on every switch, but this snapshot
        // is older than that write). A provider without the permission
        // handshake always runs unattended.
        var savedDesc = Providers.byId(savedProvider);
        var savedCanAsk = !!(savedDesc && savedDesc.caps && savedDesc.caps.askFirst);
        var effectiveMode = !savedCanAsk ? "auto"
                : ((!sameProvider && savedPerms[savedProvider] !== undefined)
                   ? savedPerms[savedProvider]
                   : (pluginData.permissionMode === "confirm" ? "confirm" : "auto"));
        AgentService.permissionMode = effectiveMode;
        // The map is authoritative when switching providers, so the single key
        // must follow it even when the property value itself did not change.
        if (pluginData.permissionMode !== effectiveMode)
            AgentService.settingChosen("permissionMode", effectiveMode);
        AgentService.restoreSessionModel = pluginData.restoreSessionModel !== false;
        AgentTheme.apply(pluginData);
        AgentService.updateNotify = pluginData.updateNotify === true;
        AgentService.checkForUpdates();
        if (pluginData.hotkey !== undefined || pluginData.voiceDialogHotkey !== undefined || pluginData.wakeToggleHotkey !== undefined)
            AgentService.applyHotkeys(pluginData.hotkey || "", pluginData.voiceDialogHotkey || "", pluginData.wakeToggleHotkey || "");
    }

    PanelWindow {
        id: agentPanel

        property bool isVisible: false

        function show() {
            // The other instance's chat may have missed a "new chat" / history
            // switch while hidden, so the feed is rebuilt from the shared state.
            agentChat.reloadMessages();
            visible = true; isVisible = true; AgentService.setPanelVisible(root.screenName, true);
            animScale = 1.0; animOpacity = 1.0;
            if (AgentService.voiceWarmup) AgentService.warmupVoice();
        }
        function hide() {
            // Closing the chat mid-dictation, mid-wake-capture or mid-speech stops cleanly.
            if (AgentService.voiceState === "recording") AgentService.cancelVoice();
            if (AgentService.wakeListeningActive) AgentService.cancelWakeListening();
            if (AgentService.ttsSpeaking) AgentService.stopTts(true);
            isVisible = false; AgentService.setPanelVisible(root.screenName, false);
            animScale = 0.92; animOpacity = 0.0;
            // Останавливаем Whisper-сервер для освобождения памяти (~900 МБ)
            AgentService.stopWhisperServer();
        }
        function toggle() {
            if (isVisible) hide();
            else AgentService.showPanelOn(root.screenName);
        }

        property real animScale: 0.92
        property real animOpacity: 0.0

        visible: isVisible || hideAnim.running || scaleAnim.running
        screen: root.parentScreen || (Quickshell.screens.length > 0 ? Quickshell.screens[0] : null)
        color: "transparent"

        // The window spans the monitor and the chat is placed inside it, so it can
        // be dragged smoothly (moving a layer-shell window means a round trip to
        // the compositor per step). Only the chat itself takes input: everything
        // else is masked out and clicks go through to the windows underneath.
        readonly property real ui: AgentService.uiScale / 100
        // Natural width of the chat, a layout size like the fixed popupWidth of the
        // DMS popouts; Window Scale zooms it.
        readonly property real chatWidth: 660 * ui
        readonly property real chatFraction: AgentService.panelFractionFor(root.screenName)
        anchors.bottom: true
        anchors.left: true
        anchors.right: true
        mask: Region { item: slot }

        // Ctrl + drag state; positions are in window coordinates.
        property bool dragging: false
        property bool dragOutside: false
        property real dragX: 0
        property real dragGrab: 0
        // The slide is only animated for a position button, not for the first layout.
        property bool animatePosition: false

        function clampX(x, width) { return Math.max(0, Math.min(Math.max(0, width - chatWidth), x)); }

        // The monitor under the pointer, by its global position; the one whose
        // vertical span also contains it wins when screens are stacked.
        function screenAt(px, py) {
            if (!screen) return null;
            var gx = screen.x + px, gy = screen.y + py, found = null;
            for (var i = 0; i < Quickshell.screens.length; i++) {
                var s = Quickshell.screens[i];
                if (gx < s.x || gx >= s.x + s.width) continue;
                if (gy >= s.y && gy < s.y + s.height) return s;
                if (!found) found = s;
            }
            return found;
        }

        function finishDrag(px, py) {
            if (!dragging) return;
            var target = px < 0 && py < 0 ? null : screenAt(px, py);
            if (target && target.name !== root.screenName) {
                // Dropped on another monitor: the chat reappears there, under the pointer.
                var tx = clampX(screen.x + px - target.x - dragGrab, target.width);
                var free = Math.max(1, target.width - chatWidth);
                AgentService.setPanelFraction(target.name, tx / free);
                dragging = false; dragOutside = false;
                AgentService.showPanelOn(target.name);
                return;
            }
            AgentService.setPanelFraction(root.screenName, dragX / Math.max(1, width - chatWidth));
            dragging = false; dragOutside = false;
        }

        Timer { id: slideTimer; interval: 300; onTriggered: agentPanel.animatePosition = false }
        Connections {
            target: AgentService
            function onPanelPositionChanged(name, position) {
                if (name !== root.screenName || agentPanel.dragging) return;
                agentPanel.animatePosition = true;
                slideTimer.restart();
            }
        }

        WlrLayershell.layer: WlrLayershell.Top
        WlrLayershell.namespace: "dms:agent"
        WlrLayershell.exclusiveZone: 0
        WlrLayershell.keyboardFocus: isVisible ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
        WlrLayershell.margins.bottom: Theme.iconSizeLarge + Theme.spacingM

        // Отсчитывается от монитора, на котором панель показана, за вычетом
        // отступа снизу; на маленьком экране не должна упереться в бар.
        implicitHeight: {
            var available = (screen ? screen.height : 1080) - WlrLayershell.margins.bottom - Theme.spacingXL * 2;
            var base = Math.max(420, Math.round(available * AgentService.panelHeightPercent / 100));
            return Math.min(available, Math.round(base * ui));
        }

        Item {
            id: slot
            width: Math.min(agentPanel.chatWidth, agentPanel.width)
            height: parent.height
            x: agentPanel.dragging ? agentPanel.dragX
                                   : agentPanel.chatFraction * Math.max(0, agentPanel.width - width)
            Behavior on x {
                enabled: agentPanel.animatePosition && !agentPanel.dragging
                NumberAnimation { duration: 180; easing.type: Easing.OutCubic }
            }

            Item {
                id: animContainer
                anchors.fill: parent
                anchors.margins: Theme.spacingS + Theme.spacingXXS
                scale: agentPanel.animScale
                // Dimmed while the pointer is past the edge: letting go there moves
                // the chat to the next monitor.
                opacity: agentPanel.animOpacity * (agentPanel.dragOutside ? 0.55 : 1)
                transformOrigin: Item.Bottom

                // The chat is laid out at its natural size and zoomed as a whole, so every
                // font, radius and gap follows the scale.
                Item {
                    id: scaler
                    width: parent.width / agentPanel.ui
                    height: parent.height / agentPanel.ui
                    scale: agentPanel.ui
                    transformOrigin: Item.TopLeft

                    DmsAgentChat {
                        id: agentChat
                        active: agentPanel.isVisible
                        screenName: root.screenName
                        anchors.fill: parent
                        onEscapePressed: agentPanel.hide()
                        onDragStarted: function(px, py) {
                            agentPanel.dragGrab = px - slot.x;
                            agentPanel.dragX = slot.x;
                            agentPanel.dragging = true;
                        }
                        onDragMoved: function(px, py) {
                            if (!agentPanel.dragging) return;
                            agentPanel.dragX = agentPanel.clampX(px - agentPanel.dragGrab, agentPanel.width);
                            var over = agentPanel.screenAt(px, py);
                            agentPanel.dragOutside = !over || over.name !== root.screenName;
                        }
                        onDragFinished: function(px, py) { agentPanel.finishDrag(px, py); }
                    }
                }
            }
        }

        Behavior on animScale {
            NumberAnimation { id: scaleAnim; duration: 250; easing.type: Easing.OutCubic }
        }

        Loader {
            active: agentChat.glassOn
            sourceComponent: GlassRegion {
                targetWindow: agentPanel
                chat: agentChat
                shown: agentPanel.isVisible
                lensScale: agentPanel.animScale * agentPanel.ui
            }
        }
        Connections {
            target: slot
            function onXChanged() { agentChat.bumpGlass(); }
        }

        Behavior on animOpacity {
            NumberAnimation {
                id: hideAnim; duration: 200; easing.type: Easing.OutCubic
                onRunningChanged: { if (!running && !agentPanel.isVisible) agentPanel.visible = false; }
            }
        }
    }

    horizontalBarPill: Component {
        Row {
            spacing: Theme.spacingXS
            DankIcon {
                visible: AgentService.busy
                name: "hourglass_top"; color: AgentTheme.warning
                size: root.iconSize; anchors.verticalCenter: parent.verticalCenter
            }
            Image {
                visible: !AgentService.busy
                source: root.aiIconSource(AgentTheme.primary)
                width: root.iconSize; height: root.iconSize
                sourceSize: Qt.size(root.iconSize * 2, root.iconSize * 2)
                smooth: true; anchors.verticalCenter: parent.verticalCenter
            }
            StyledText {
                anchors.verticalCenter: parent.verticalCenter
                text: AgentService.busy ? "Working..."
                    : (AgentService.wakeListeningActive ? AgentService.tr("pill.wakeListening") : AgentService.pillLabel)
                color: Theme.surfaceText; font.pixelSize: Theme.fontSizeSmall
            }
            Rectangle {
                id: wakeDot
                visible: AgentService.wakeEnabled
                width: 7; height: 7; radius: 3.5
                anchors.verticalCenter: parent.verticalCenter
                color: (AgentService.wakeListeningActive || AgentService.wakeState === "triggered" || AgentService.wakeState === "error")
                    ? AgentTheme.error
                    : (AgentService.wakeState === "paused" ? "#f59e0b" : "#22c55e")
                opacity: 1.0
                SequentialAnimation on opacity {
                    running: AgentService.wakeEnabled && (AgentService.wakeState === "listening" || AgentService.wakeState === "triggered" || AgentService.wakeListeningActive)
                    loops: Animation.Infinite
                    onRunningChanged: if (!running) wakeDot.opacity = 1.0
                    NumberAnimation { to: 0.35; duration: (AgentService.wakeListeningActive || AgentService.wakeState === "triggered") ? 350 : 1200; easing.type: Easing.InOutSine }
                    NumberAnimation { to: 1.0; duration: (AgentService.wakeListeningActive || AgentService.wakeState === "triggered") ? 350 : 1200; easing.type: Easing.InOutSine }
                }
            }
        }
    }

    verticalBarPill: Component {
        Column {
            spacing: Theme.spacingXXS
            DankIcon {
                visible: AgentService.busy
                name: "hourglass_top"; color: AgentTheme.warning
                size: root.iconSize; anchors.horizontalCenter: parent.horizontalCenter
            }
            Image {
                visible: !AgentService.busy
                source: root.aiIconSource(AgentTheme.primary)
                width: root.iconSize; height: root.iconSize
                sourceSize: Qt.size(root.iconSize * 2, root.iconSize * 2)
                smooth: true; anchors.horizontalCenter: parent.horizontalCenter
            }
            StyledText {
                anchors.horizontalCenter: parent.horizontalCenter
                text: AgentService.busy ? "..." : "AI"
                color: Theme.surfaceText; font.pixelSize: Theme.fontSizeSmall
            }
            Rectangle {
                visible: AgentService.wakeEnabled
                width: 6; height: 6; radius: 3
                anchors.horizontalCenter: parent.horizontalCenter
                color: (AgentService.wakeListeningActive || AgentService.wakeState === "triggered" || AgentService.wakeState === "error")
                    ? AgentTheme.error
                    : (AgentService.wakeState === "paused" ? "#f59e0b" : "#22c55e")
            }
        }
    }

    pillClickAction: function() {
        agentPanel.toggle();
    }

    pillRightClickAction: function() {
        AgentService.toggleWake();
    }
}
