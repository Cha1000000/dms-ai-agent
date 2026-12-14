import QtQuick
import QtQuick.Layouts
import QtQuick.Effects
import Quickshell
import qs.Common
import qs.Widgets
import qs.Services
import "markdown2html.js" as Md

Item {
    id: chatRoot

    // Control sizes come from the DMS theme tokens (Theme.iconSize*, spacing*,
    // cornerRadius), so the chat keeps the shell's metrics; Window Scale then
    // zooms the result as a whole.
    readonly property real gap: Theme.spacingXS + Theme.spacingXXS
    readonly property real inset: Theme.spacingM + Theme.spacingXXS               // card and bubble padding
    readonly property real buttonSize: Theme.iconSizeLarge                        // send, capture, screenshot
    readonly property real controlSize: Theme.iconSize + Theme.spacingXS          // attach, text buttons, tool rows
    readonly property real chipSize: Theme.iconSize + Theme.spacingXXS            // toolbar chips and buttons
    readonly property real miniButtonSize: Theme.iconSizeSmall + Theme.spacingXS  // actions inside a row
    readonly property real rowHeight: Theme.iconSizeLarge                         // menu rows
    readonly property real fieldHeight: Theme.iconSizeLarge + Theme.spacingXXS    // text fields in popups
    readonly property real iconMedium: Theme.iconSizeSmall + Theme.spacingXXS
    readonly property real iconSmall: Theme.iconSizeSmall - Theme.spacingXXS
    readonly property real iconTiny: Theme.iconSizeSmall - Theme.spacingXS
    // Layout sizes rather than control metrics, like the fixed popupWidth of the
    // DMS popouts. Menus, popups and dialogs are upper bounds and still shrink to
    // fit a narrow chat.
    readonly property real menuWidth: 230
    // Upper bound for a scrollable menu: the list is capped by the space
    // above the input card, so a long model catalog scrolls instead of
    // running off the screen.
    readonly property real menuMaxHeight: Math.max(rowHeight * 3, Math.min(height * 0.8, height - inputCard.height - Theme.spacingL))
    readonly property real effortMenuWidth: 150
    readonly property real workDirPopupWidth: 380
    readonly property real dialogWidth: 340
    readonly property real permissionDialogWidth: 380
    readonly property real confirmButtonWidth: 92
    readonly property real permissionButtonWidth: 110
    readonly property real permissionTextMaxHeight: 260
    readonly property real attachmentHeight: 58
    readonly property real attachmentImageWidth: 84
    readonly property real attachmentMaxWidth: 150
    readonly property real folderChipMaxWidth: 104
    readonly property real folderNameMaxWidth: 68
    // The model chip must not push the buttons on the toolbar row out of the
    // window: the name is cut (Providers.chipLabel) and the chip itself is
    // capped in width.
    readonly property real modelChipMaxWidth: 132
    readonly property real modelNameMaxWidth: 104

    signal escapePressed()
    // Ctrl + left button drag moves the chat; the window's owner does the moving.
    // Coordinates are the pointer's in the window, which stay put while the chat
    // slides under it (an item's own coordinates would not).
    signal dragStarted(real windowX, real windowY)
    signal dragMoved(real windowX, real windowY)
    signal dragFinished(real windowX, real windowY)

    // Text size without opening the settings: Ctrl + wheel, Ctrl + "+" / "-"
    // (main row or numpad), Ctrl + 0 for the default.
    function handleZoomKey(event) {
        if (!(event.modifiers & Qt.ControlModifier)) return;
        if (event.key === Qt.Key_Plus || event.key === Qt.Key_Equal) AgentService.setBubbleFontSize(AgentService.bubbleFontSize + 1);
        else if (event.key === Qt.Key_Minus) AgentService.setBubbleFontSize(AgentService.bubbleFontSize - 1);
        else if (event.key === Qt.Key_0) AgentService.setBubbleFontSize(AgentService.bubbleFontSizeDefault);
        else return;
        event.accepted = true;
    }

    // Keys the focused item doesn't take bubble up to here (e.g. from the
    // read-only bubble text). The input field calls handleZoomKey itself: numpad
    // keys carry KeypadModifier next to Ctrl, so TextEdit no longer sees a Ctrl
    // shortcut, types the "+" and swallows the event.
    Keys.onPressed: function(event) { handleZoomKey(event); }

    // Copying a bubble takes the focus away from the input field, so it is handed
    // straight back — otherwise typing silently goes nowhere after a copy.
    function copyToClipboard(text) {
        if (!text) return;
        Quickshell.clipboardText = text;
        inputField.forceActiveFocus();
    }

    // Small chip shown in the corner of a bubble on hover.
    component CopyChip: Rectangle {
        id: chip

        property string label: ""
        property color fg: AgentTheme.surfaceVariantText
        property color bg: AgentTheme.surfaceVariant
        property color copiedColor: AgentTheme.primary
        property bool copied: false

        signal requested()

        width: chipRow.width + Theme.spacingM
        height: chatRoot.iconMedium
        radius: height / 2
        color: chipArea.containsMouse ? Theme.withAlpha(chip.bg, 1.0) : Theme.withAlpha(chip.bg, 0.85)
        border.width: 1
        border.color: Theme.withAlpha(chip.fg, 0.25)

        Timer { id: chipTimer; interval: 1200; onTriggered: chip.copied = false }

        Row {
            id: chipRow
            anchors.centerIn: parent
            spacing: Theme.spacingXXS

            DankIcon {
                name: chip.copied ? "check" : "content_copy"
                size: chatRoot.iconTiny
                color: chip.copied ? chip.copiedColor : chip.fg
                anchors.verticalCenter: parent.verticalCenter
            }

            StyledText {
                text: chip.copied ? AgentService.tr("bubble.copied") : chip.label
                font.pixelSize: Theme.fontSizeSmall
                color: chip.copied ? chip.copiedColor : chip.fg
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        MouseArea {
            id: chipArea
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: { chip.requested(); chip.copied = true; chipTimer.restart(); }
        }
    }

    // --- Tooltips for the icon-only buttons ---
    // Drawn inside the chat rather than as a layer of their own: the panel is
    // tall enough that a tip above a toolbar button always fits.
    property string tipText: ""
    property real tipCenterX: 0
    property real tipTopY: 0

    function showTip(item, text) {
        var point = item.mapToItem(chatRoot, item.width / 2, 0);
        tipCenterX = point.x;
        tipTopY = point.y;
        tipText = text;
    }

    function hideTip(text) {
        // Only the tip that is actually showing may hide it: leaving one button
        // for the next often arrives after the next one has already asked.
        if (tipText === text) tipText = "";
    }

    // Dropped inside a button; shows its text after a short hover.
    component TipArea: Item {
        id: tip

        property string text: ""
        // The text this tip put up, so it can still take it down after a click
        // has changed the text (Show ↔ Hide, Send ↔ Stop).
        property string shownText: ""

        anchors.fill: parent

        function hide() {
            if (shownText !== "") chatRoot.hideTip(shownText);
            shownText = "";
        }

        // A click that changes the text takes the old tip down; the new one shows
        // after the usual delay if the pointer is still there.
        onTextChanged: { hide(); if (tipHover.hovered) tipTimer.restart(); }

        // On the button itself: a handler on this overlay item would take the hover
        // from the button's MouseArea underneath, and the button would never light up.
        HoverHandler { id: tipHover; parent: tip.parent }

        Timer {
            id: tipTimer
            interval: 450
            onTriggered: if (tipHover.hovered && tip.text !== "") { tip.shownText = tip.text; chatRoot.showTip(tip, tip.text); }
        }

        onEnabledChanged: if (!enabled) hide()

        Connections {
            target: tipHover
            function onHoveredChanged() {
                if (tipHover.hovered) tipTimer.restart();
                else { tipTimer.stop(); tip.hide(); }
            }
        }
    }

    // Set by the panel: several instances exist (one per bar), only the shown one takes dictation.
    property bool active: true

    // Liquid glass: translucent bubbles over a blurred background. Without blur
    // (switched off in DMS, or not supported by the compositor) a translucent
    // bubble is hard to read, so the bubbles stay solid then.
    readonly property bool glassOn: AgentService.liquidGlass && AgentTheme.glassAllowed && BlurService.enabled
    readonly property real panelAlpha: AgentService.backgroundOpacity / 100
    // In Liquid Glass mode, the slider scales the tint density linearly from its
    // designed opacity at 100%, so lower values make the glass clearer.
    function glassTint(alpha) {
        return Math.max(0, Math.min(1, alpha * panelAlpha));
    }
    // Text on your own bubbles: keep the theme's primaryText when it contrasts well
    // with the bubble fill, otherwise pick whichever of light/dark wins WCAG contrast.
    readonly property bool bubbleGradient: AgentTheme.neonEnabled
    readonly property color userBubbleText: AgentTheme.contrastText(AgentTheme.bubbleFrom, AgentTheme.bubbleTo, AgentTheme.primaryText)
    function bubbleColor(base, glassAlpha) {
        return Theme.withAlpha(base, glassOn ? glassTint(glassAlpha) : panelAlpha);
    }

    // Everything that gets its own patch of blur. The panel builds the blur
    // region from this list; each entry's own radius rounds its patch.
    // A reload adds or drops every bubble at once, so the list is published
    // once per event loop pass rather than once per bubble.
    property var glassItems: []
    property var glassPending: []
    function glassReg(item) { glassPending.push(item); Qt.callLater(glassPublish); }
    function glassUnreg(item) {
        var i = glassPending.indexOf(item);
        if (i >= 0) glassPending.splice(i, 1);
        Qt.callLater(glassPublish);
    }
    function glassPublish() { glassItems = glassPending.slice(); }

    // A region is a fixed rect in window coordinates, so it has to be redone
    // whenever an item moves: scrolling, a growing bubble, the open animation.
    // Anything that moves one bumps the tick, and the regions re-read it.
    // Moves come in bursts (one token moves every bubble below it), and a bubble
    // can move before its parent has laid it out, so the bump is deferred to
    // after the layout pass and coalesced. A hidden chat (one instance per bar)
    // does not track anything.
    property int glassTick: 0
    property bool glassBumpQueued: false
    function bumpGlass() {
        if (!glassOn || !active || glassBumpQueued) return;
        glassBumpQueued = true;
        Qt.callLater(function() { glassBumpQueued = false; glassTick++; });
    }
    // The part of a bubble inside the feed, in the bubble's own coordinates. A
    // bubble scrolled past the edge must not leave blur behind, and the part
    // that is left is what gets the glass. The input card is never cut.
    function glassPart(item) {
        // A bubble being destroyed can still be asked once before the list drops it.
        if (!item || !item.parent || !item.visible) return Qt.rect(0, 0, 0, 0);
        if (item === inputCard || item === activityBar) return Qt.rect(0, 0, item.width, item.height);
        var f = messageFlick.mapToItem(item, 0, 0);
        var top = Math.max(0, f.y), bottom = Math.min(item.height, f.y + messageFlick.height);
        var left = Math.max(0, f.x), right = Math.min(item.width, f.x + messageFlick.width);
        if (bottom <= top || right <= left) return Qt.rect(0, 0, 0, 0);
        return Qt.rect(left, top, right - left, bottom - top);
    }
    // The same part in window coordinates, for the blur region.
    function glassRect(item) {
        var p = glassPart(item);
        if (p.width <= 0 || p.height <= 0) return p;
        var a = item.mapToItem(null, p.x, p.y), b = item.mapToItem(null, p.x + p.width, p.y + p.height);
        // Region coordinates are integers: round to nearest pixel so fractional
        // uiScale does not extend the compositor glass lens outside the card edge.
        var x0 = Math.round(a.x), y0 = Math.round(a.y);
        return Qt.rect(x0, y0, Math.max(0, Math.round(b.x) - x0), Math.max(0, Math.round(b.y) - y0));
    }

    // Which monitor this chat belongs to — the position buttons are per-monitor.
    property string screenName: ""

    // Mic button and its twin that listens to the speakers. Both drive the same
    // single recording, so only the one that started it lights up; the other is
    // dimmed meanwhile — two recordings at once would have nothing to transcribe
    // into, and there is one Whisper anyway.
    component CaptureButton: Rectangle {
        id: capture

        property string source: "mic"
        property bool isDialogButton: false
        property string idleIcon: "mic"
        property string tip: ""
        property real buttonDimension: chatRoot.buttonSize
        property real iconDimension: chatRoot.iconMedium

        readonly property bool dialogBehavior: isDialogButton || (source === "mic" && AgentService.voiceMicMode === "dialog")
        readonly property bool active: AgentService.voiceState !== "idle"
            && AgentService.voiceSource === capture.source
            && (capture.source === "output" || AgentService.voiceDialogActive === capture.dialogBehavior)
        readonly property bool recording: active && AgentService.voiceState === "recording"
        readonly property bool transcribing: active && AgentService.voiceState === "transcribing"
        readonly property bool otherBusy: AgentService.voiceState !== "idle" && !active
        readonly property bool warmingUp: AgentService.voiceWarmupInProgress

        // While the agent answers, the capture buttons stay only for the
        // providers that read the next message from stdin (Claude Code,
        // CheapVibeCode): the other CLIs take their prompt as an argument and
        // cannot be fed a voice message without starting a second run.
        visible: !AgentService.busy
            || (!dialogBehavior && AgentService.providerOrClaude.caps && AgentService.providerOrClaude.caps.stdinEnabled)
        width: buttonDimension; height: width; radius: height / 2
        Layout.preferredWidth: width; Layout.preferredHeight: height
        Layout.minimumWidth: width; Layout.maximumWidth: width
        opacity: otherBusy || warmingUp ? 0.5 : 1
        color: recording ? Theme.withAlpha(AgentTheme.error, 0.18)
            : (isDialogButton ? Theme.withAlpha(AgentTheme.primary, captureArea.containsMouse ? 0.25 : 0.14)
               : (captureArea.containsMouse && !otherBusy && !warmingUp ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent"))
        border.width: (!isDialogButton && dialogBehavior && !recording) ? 1.5 : 0
        border.color: AgentTheme.primary

        DankIcon {
            id: captureIcon
            anchors.centerIn: parent
            name: transcribing ? "progress_activity" : (recording ? "stop" : capture.idleIcon)
            color: recording ? AgentTheme.error
                : (dialogBehavior && !warmingUp ? AgentTheme.accentOnTint
                   : (warmingUp ? Theme.withAlpha(AgentTheme.surfaceVariantText, 0.5) : AgentTheme.surfaceVariantText))
            size: capture.iconDimension
            RotationAnimation on rotation {
                running: transcribing; loops: Animation.Infinite
                from: 0; to: 360; duration: 900
                onRunningChanged: if (!running) captureIcon.rotation = 0
            }
        }

        SequentialAnimation on opacity {
            running: capture.recording; loops: Animation.Infinite
            NumberAnimation { to: 0.55; duration: 700; easing.type: Easing.InOutSine }
            NumberAnimation { to: 1.0; duration: 700; easing.type: Easing.InOutSine }
            onRunningChanged: if (!running) capture.opacity = capture.otherBusy ? 0.35 : 1
        }

        MouseArea {
            id: captureArea
            anchors.fill: parent
            hoverEnabled: true
            enabled: !capture.transcribing && !capture.otherBusy && !AgentService.voiceWarmupInProgress
            cursorShape: Qt.PointingHandCursor
            onClicked: {
                if (capture.recording) AgentService.stopVoice();
                else if (capture.dialogBehavior) AgentService.startVoiceDialog(false);
                else AgentService.startVoice(capture.source);
            }
        }

        TipArea { text: capture.tip }
    }

    // One of the three position buttons on the toolbar.
    component PositionButton: Rectangle {
        id: posButton

        property string position: "center"
        property string iconName: ""
        property string tip: ""
        property real chipDimension: chatRoot.chipSize
        property real iconDimension: Theme.iconSizeSmall

        readonly property bool current: AgentService.panelPositionFor(chatRoot.screenName) === posButton.position

        width: chipDimension; height: width; radius: height / 2
        Layout.preferredWidth: width; Layout.preferredHeight: height
        Layout.minimumWidth: width; Layout.maximumWidth: width
        color: posButton.current ? Theme.withAlpha(AgentTheme.primary, 0.15)
                                 : (posArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent")

        DankIcon {
            anchors.centerIn: parent
            name: posButton.iconName
            color: posButton.current ? AgentTheme.primary : AgentTheme.surfaceVariantText
            size: posButton.iconDimension
        }

        MouseArea {
            id: posArea
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: AgentService.setPanelPosition(chatRoot.screenName, posButton.position)
        }

        TipArea { text: posButton.tip }
    }

    Timer {
        interval: 5000
        running: AgentService.voiceError !== ""
        onTriggered: AgentService.voiceError = ""
    }

    Timer {
        interval: 5000
        running: AgentService.attachError !== ""
        onTriggered: AgentService.attachError = ""
    }

    // Drawn behind the card instead of through a layer on it: a layer renders the card's text
    // and icons into a texture, which makes them soft. A shadow under a translucent card
    // would darken what shows through, so it is for the opaque look only.
    RectangularShadow {
        visible: !chatRoot.glassOn && chatRoot.panelAlpha >= 0.99
        x: inputCard.x; y: inputCard.y; width: inputCard.width; height: inputCard.height
        z: inputCard.z - 1
        radius: inputCard.radius
        blur: 16
        offset: Qt.vector2d(0, -2)
        color: Theme.withAlpha(AgentTheme.shadow, 0.4)
    }

    // --- Input Card (anchored to bottom) ---
    Rectangle {
        id: inputCard
        anchors.bottom: parent.bottom
        anchors.left: parent.left
        anchors.right: parent.right
        height: inputCol.height
        radius: Theme.cornerRadius + Theme.spacingS; color: chatRoot.bubbleColor(AgentTheme.surfaceContainer, 0.76)
        z: 10

        Component.onCompleted: chatRoot.glassReg(inputCard)
        Component.onDestruction: chatRoot.glassUnreg(inputCard)
        onYChanged: chatRoot.bumpGlass()
        onHeightChanged: chatRoot.bumpGlass()

        Loader { anchors.fill: parent; active: chatRoot.glassOn; sourceComponent: GlassSpecular { radius: Theme.cornerRadius + Theme.spacingS } }

        ColumnLayout {
            id: inputCol; width: parent.width; spacing: 0

            // Waiting to go with the next message. Click one to open it, the
            // cross drops it.
            Flow {
                Layout.fillWidth: true
                Layout.leftMargin: chatRoot.inset; Layout.rightMargin: chatRoot.inset
                Layout.topMargin: AgentService.pendingAttachments.length > 0 ? Theme.spacingM : 0
                spacing: Theme.spacingS
                visible: AgentService.pendingAttachments.length > 0

                Repeater {
                    model: AgentService.pendingAttachments

                    Rectangle {
                        required property var modelData

                        readonly property string path: modelData.path
                        readonly property string fileName: path.substring(path.lastIndexOf("/") + 1)
                        readonly property bool isImage: /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(path)

                        width: isImage ? chatRoot.attachmentImageWidth : Math.min(chatRoot.attachmentMaxWidth, nameText.implicitWidth + Theme.spacingXL + Theme.spacingL)
                        height: chatRoot.attachmentHeight; radius: Theme.cornerRadius - Theme.spacingXS
                        clip: true
                        color: AgentTheme.surfaceVariant
                        border.width: 1
                        border.color: attachArea.containsMouse ? AgentTheme.primary : Theme.withAlpha(AgentTheme.outlineVariant, 0.5)

                        Image {
                            visible: parent.isImage
                            anchors.fill: parent
                            anchors.margins: 1
                            source: parent.isImage ? "file://" + parent.path : ""
                            fillMode: Image.PreserveAspectCrop
                            asynchronous: true
                            cache: false
                        }

                        Column {
                            visible: !parent.isImage
                            anchors.centerIn: parent
                            width: parent.width - Theme.spacingL
                            spacing: Theme.spacingXXS

                            DankIcon {
                                anchors.horizontalCenter: parent.horizontalCenter
                                name: "description"; size: Theme.iconSizeSmall + Theme.spacingXS; color: AgentTheme.surfaceVariantText
                            }

                            StyledText {
                                id: nameText
                                width: parent.width
                                text: fileName
                                font.pixelSize: Theme.fontSizeSmall
                                color: AgentTheme.surfaceText
                                elide: Text.ElideMiddle
                                horizontalAlignment: Text.AlignHCenter
                            }
                        }

                        MouseArea {
                            id: attachArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: AgentService.openAttachment(parent.path)
                        }

                        Rectangle {
                            anchors.top: parent.top; anchors.right: parent.right
                            anchors.margins: Theme.spacingXXS
                            width: Theme.iconSizeSmall; height: width; radius: height / 2
                            color: dropAttachArea.containsMouse ? AgentTheme.danger
                                                                : Theme.withAlpha(AgentTheme.shadow, 0.6)

                            DankIcon {
                                anchors.centerIn: parent
                                name: "close"; size: chatRoot.iconTiny; color: AgentTheme.onDark
                            }

                            MouseArea {
                                id: dropAttachArea
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: AgentService.removeAttachment(parent.parent.path)
                            }
                        }
                    }
                }
            }

            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: Math.max(chatRoot.buttonSize + Theme.spacingM, inputField.contentHeight + Theme.spacingXL)

                // Opens the desktop's own file chooser — the same dialog a
                // browser shows for "choose a file".
                Rectangle {
                    id: attachButton
                    width: chatRoot.controlSize; height: width; radius: height / 2
                    anchors.left: parent.left; anchors.leftMargin: Theme.spacingM
                    anchors.verticalCenter: parent.verticalCenter
                    color: attachBtnArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.35) : "transparent"

                    DankIcon {
                        anchors.centerIn: parent
                        name: "attach_file"; size: Theme.iconSizeSmall
                        color: AgentTheme.surfaceVariantText
                    }

                    MouseArea {
                        id: attachBtnArea
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: AgentService.pickFiles()
                    }

                    TipArea { text: AgentService.tr("tip.attach") }
                }

                DankTextEdit {
                    id: inputField
                    anchors.fill: parent
                    anchors.leftMargin: attachButton.x + attachButton.width + chatRoot.gap - Theme.spacingM; anchors.rightMargin: chatRoot.gap
                    topPadding: Theme.spacingM; bottomPadding: Theme.spacingM
                    backgroundColor: "transparent"
                    normalBorderColor: "transparent"; focusedBorderColor: "transparent"
                    borderWidth: 0; focusedBorderWidth: 0
                    textColor: AgentTheme.surfaceText
                    placeholderColor: AgentTheme.surfaceVariantText
                    placeholderText: (AgentService.voiceState === "recording" || AgentService.wakeListeningActive)
                        ? AgentService.tr("input.listening")
                        : AgentService.tr("input.placeholder")
                    font.pixelSize: Theme.fontSizeMedium
                    keyForwardTargets: [inputKeys]

                    // The card grows with the wrapped text; DankTextEdit does not expose
                    // its height, so a hidden label with the same width and font measures it.
                    readonly property real contentHeight: inputMeasure.contentHeight
                    StyledText {
                        id: inputMeasure
                        visible: false
                        x: Theme.spacingM; width: inputField.width - Theme.spacingM * 2
                        text: inputField.text + "\u200b"
                        font: inputField.font
                        wrapMode: Text.Wrap
                    }

                    Item {
                        id: inputKeys
                        Keys.onPressed: function(event) { chatRoot.handleZoomKey(event); }
                        Keys.onReturnPressed: function(event) {
                            if (event.modifiers & Qt.ShiftModifier) event.accepted = false;
                            else { event.accepted = true; sendCurrentMessage(); }
                        }
                        Keys.onEscapePressed: function(event) {
                            event.accepted = true;
                            if (AgentService.voiceState === "recording") AgentService.cancelVoice();
                            else if (AgentService.wakeListeningActive) AgentService.cancelWakeListening();
                            else if (AgentService.ttsSpeaking) AgentService.stopTts(true);
                            else chatRoot.escapePressed();
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true; Layout.leftMargin: chatRoot.inset; Layout.rightMargin: chatRoot.inset
                height: 1; color: Theme.withAlpha(AgentTheme.outlineVariant, 0.3)
            }

            Item {
                id: toolbarWrap
                Layout.fillWidth: true; Layout.preferredHeight: chatRoot.buttonSize + Theme.spacingS

                // Fluid toolbar metrics: automatically scale icon buttons and
                // spacing down when effort + dual voice buttons + timer share
                // the row, so Send never overflows the right card border.
                readonly property bool crowded: (AgentService.ttsBackend !== "off" && AgentService.voiceMicMode === "dictate")
                    || effortButton.visible || AgentService.voiceState === "recording"
                readonly property real widthFactor: Math.max(0.74, Math.min(1.0, (toolbarWrap.width - 110) / 530))
                readonly property real btnScale: crowded ? Math.min(0.84, widthFactor) : widthFactor
                readonly property real chipScale: crowded ? Math.min(0.90, widthFactor) : widthFactor
                readonly property real tbBtnSize: Math.max(24, Math.round(chatRoot.buttonSize * btnScale))
                readonly property real tbChipSize: Math.max(22, Math.round(chatRoot.chipSize * chipScale))
                readonly property real tbIconMedium: Math.max(14, Math.round(chatRoot.iconMedium * (crowded ? 0.88 : 1.0)))
                readonly property real tbIconSmall: Math.max(12, Math.round(Theme.iconSizeSmall * (crowded ? 0.90 : 1.0)))
                readonly property real tbGap: crowded ? Math.max(2, Math.round(Theme.spacingXXS)) : Theme.spacingXS

                TextMetrics {
                    id: modelTextMetrics
                    font.pixelSize: Theme.fontSizeSmall
                    text: AgentService.chipLabel(AgentService.claudeModel)
                }
                TextMetrics {
                    id: effortTextMetrics
                    font.pixelSize: Theme.fontSizeSmall
                    text: AgentService.tr("effort." + (AgentService.activeEffort || "auto"))
                }
                TextMetrics {
                    id: folderTextMetrics
                    font.pixelSize: Theme.fontSizeSmall
                    text: AgentService.customWorkDir !== "" ? AgentService.customWorkDir.split("/").pop() : AgentService.tr("workdir.default")
                }

                RowLayout {
                    id: toolbarRow
                    anchors.fill: parent; anchors.leftMargin: Theme.spacingS; anchors.rightMargin: Theme.spacingS; spacing: toolbarWrap.tbGap

                    // Model dropdown (fluid width with elide)
                    Rectangle {
                        id: modelChip
                        readonly property real naturalW: Math.max(52, Math.min(Math.ceil(modelTextMetrics.width) + 2 + chatRoot.iconSmall + Theme.spacingM + Theme.spacingXS, chatRoot.modelChipMaxWidth))
                        Layout.fillWidth: true
                        Layout.preferredWidth: naturalW
                        Layout.maximumWidth: naturalW
                        Layout.minimumWidth: 52
                        height: toolbarWrap.tbChipSize; radius: height / 2
                        Layout.alignment: Qt.AlignVCenter
                        color: modelDropArea.containsMouse || modelDropdown.visible ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent"

                        Row {
                            id: modelRow
                            anchors.centerIn: parent; spacing: Theme.spacingXXS
                            StyledText {
                                width: Math.max(0, Math.min(Math.ceil(modelTextMetrics.width) + 2, modelChip.width - chatRoot.iconSmall - Theme.spacingS - Theme.spacingXXS))
                                text: AgentService.chipLabel(AgentService.claudeModel)
                                wrapMode: Text.NoWrap
                                elide: Text.ElideRight
                                font.pixelSize: Theme.fontSizeSmall; color: AgentTheme.surfaceVariantText
                                anchors.verticalCenter: parent.verticalCenter
                            }
                            DankIcon { name: modelDropdown.visible ? "expand_less" : "expand_more"; color: AgentTheme.surfaceVariantText; size: chatRoot.iconSmall; anchors.verticalCenter: parent.verticalCenter }
                        }

                        MouseArea { id: modelDropArea; anchors.fill: parent; hoverEnabled: true; onClicked: { effortDropdown.visible = false; workDirPopup.visible = false; modelDropdown.visible = !modelDropdown.visible; if (modelDropdown.visible) AgentService.refreshModels(); } }
                        // The full name, vendor and all: the chip shows only the model.
                        TipArea { text: AgentService.modelLabel(AgentService.claudeModel) }
                    }

                    // Effort (fluid width; elides or collapses to icon if needed)
                    Rectangle {
                        id: effortButton
                        visible: AgentService.effortLevels.length > 0
                        readonly property real naturalW: Math.max(toolbarWrap.tbChipSize, Math.min(Math.ceil(effortTextMetrics.width) + 2 + chatRoot.iconSmall + chatRoot.inset + Theme.spacingXS, 96))
                        Layout.fillWidth: true
                        Layout.preferredWidth: naturalW
                        Layout.maximumWidth: naturalW
                        Layout.minimumWidth: toolbarWrap.tbChipSize
                        height: toolbarWrap.tbChipSize; radius: height / 2
                        Layout.alignment: Qt.AlignVCenter
                        color: AgentService.activeEffort !== "" ? Theme.withAlpha(AgentTheme.primary, 0.15) : (effortArea.containsMouse || effortDropdown.visible ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent")
                        Row {
                            id: effortRow; anchors.centerIn: parent; spacing: Theme.spacingXXS
                            DankIcon { name: "neurology"; color: AgentService.activeEffort !== "" ? AgentTheme.accentOnTint : AgentTheme.surfaceVariantText; size: chatRoot.iconSmall; anchors.verticalCenter: parent.verticalCenter }
                            StyledText {
                                visible: effortButton.width > toolbarWrap.tbChipSize + 14
                                width: Math.max(0, Math.min(Math.ceil(effortTextMetrics.width) + 2, effortButton.width - chatRoot.iconSmall - Theme.spacingM - Theme.spacingXXS))
                                text: AgentService.tr("effort." + (AgentService.activeEffort || "auto"))
                                wrapMode: Text.NoWrap
                                elide: Text.ElideRight
                                font.pixelSize: Theme.fontSizeSmall; color: AgentService.activeEffort !== "" ? AgentTheme.accentOnTint : AgentTheme.surfaceVariantText; anchors.verticalCenter: parent.verticalCenter
                            }
                        }
                        MouseArea {
                            id: effortArea; anchors.fill: parent; hoverEnabled: true
                            onClicked: {
                                effortDropdown.leftOffset = effortButton.mapToItem(chatRoot, 0, 0).x;
                                effortDropdown.visible = !effortDropdown.visible;
                                modelDropdown.visible = false; workDirPopup.visible = false;
                            }
                        }
                        TipArea { text: AgentService.tr("effort." + (AgentService.activeEffort || "auto")) }
                    }

                    // Working directory: fluid width with elide
                    Rectangle {
                        id: workDirButton
                        readonly property real naturalW: Math.max(toolbarWrap.tbChipSize, Math.min(Math.ceil(folderTextMetrics.width) + 2 + chatRoot.iconSmall + chatRoot.inset + Theme.spacingXS, chatRoot.folderChipMaxWidth))
                        Layout.fillWidth: true
                        Layout.preferredWidth: naturalW
                        Layout.maximumWidth: naturalW
                        Layout.minimumWidth: toolbarWrap.tbChipSize
                        height: toolbarWrap.tbChipSize; radius: height / 2
                        Layout.alignment: Qt.AlignVCenter
                        color: AgentService.customWorkDir !== "" ? Theme.withAlpha(AgentTheme.surfaceVariant, 0.3)
                            : (workDirArea.containsMouse || workDirPopup.visible ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent")
                        Row {
                            id: folderRow; anchors.centerIn: parent; spacing: Theme.spacingXXS
                            DankIcon { name: "folder"; color: AgentTheme.surfaceVariantText; size: chatRoot.iconSmall; anchors.verticalCenter: parent.verticalCenter }
                            StyledText {
                                visible: workDirButton.width > toolbarWrap.tbChipSize + 14
                                text: AgentService.customWorkDir !== "" ? AgentService.customWorkDir.split("/").pop() : AgentService.tr("workdir.default")
                                width: Math.max(0, Math.min(Math.ceil(folderTextMetrics.width) + 2, workDirButton.width - chatRoot.iconSmall - Theme.spacingM - Theme.spacingXXS))
                                wrapMode: Text.NoWrap
                                elide: Text.ElideRight
                                font.pixelSize: Theme.fontSizeSmall; color: AgentTheme.surfaceVariantText; anchors.verticalCenter: parent.verticalCenter
                            }
                        }
                        MouseArea {
                            id: workDirArea; anchors.fill: parent; hoverEnabled: true
                            onClicked: {
                                modelDropdown.visible = false; effortDropdown.visible = false;
                                workDirPopup.leftOffset = workDirButton.mapToItem(chatRoot, 0, 0).x;
                                workDirPopup.visible = !workDirPopup.visible;
                                if (workDirPopup.visible) workDirPopup.open();
                            }
                        }
                        TipArea { text: AgentService.tr("tip.workDir") + ": " + AgentService.workDir }
                    }

                    // New chat
                    Rectangle {
                        width: toolbarWrap.tbChipSize; height: width; radius: height / 2
                        Layout.preferredWidth: width; Layout.preferredHeight: height
                        Layout.minimumWidth: width; Layout.maximumWidth: width
                        Layout.alignment: Qt.AlignVCenter
                        color: newChatArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent"
                        DankIcon { anchors.centerIn: parent; name: "add"; color: AgentTheme.surfaceVariantText; size: toolbarWrap.tbIconSmall }
                        MouseArea { id: newChatArea; anchors.fill: parent; hoverEnabled: true; onClicked: { AgentService.clearMessages(); AgentService.clearAttachments(false); messageModel.clear(); } }
                        TipArea { text: AgentService.tr("tip.newChat") }
                    }

                    // History
                    Rectangle {
                        width: toolbarWrap.tbChipSize; height: width; radius: height / 2
                        Layout.preferredWidth: width; Layout.preferredHeight: height
                        Layout.minimumWidth: width; Layout.maximumWidth: width
                        Layout.alignment: Qt.AlignVCenter
                        color: historyArea.containsMouse || historyDropdown.visible ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent"
                        DankIcon { anchors.centerIn: parent; name: "history"; color: AgentTheme.surfaceVariantText; size: toolbarWrap.tbIconSmall }
                        MouseArea { id: historyArea; anchors.fill: parent; hoverEnabled: true; onClicked: { AgentService.loadHistory(); historyDropdown.visible = !historyDropdown.visible; } }
                        TipArea { text: AgentService.tr("tip.history") }
                    }

                    // Where the chat window sits on this monitor.
                    PositionButton { position: "left";   iconName: "align_horizontal_left";   tip: AgentService.tr("tip.posLeft");   chipDimension: toolbarWrap.tbChipSize; iconDimension: toolbarWrap.tbIconSmall; Layout.alignment: Qt.AlignVCenter }
                    PositionButton { position: "center"; iconName: "align_horizontal_center"; tip: AgentService.tr("tip.posCenter"); chipDimension: toolbarWrap.tbChipSize; iconDimension: toolbarWrap.tbIconSmall; Layout.alignment: Qt.AlignVCenter }
                    PositionButton { position: "right";  iconName: "align_horizontal_right";  tip: AgentService.tr("tip.posRight");  chipDimension: toolbarWrap.tbChipSize; iconDimension: toolbarWrap.tbIconSmall; Layout.alignment: Qt.AlignVCenter }

                    Item { Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 2 }

                    // Voice input: recording timer, TTS toggle/stop, screenshot, capture buttons
                    StyledText {
                        visible: AgentService.voiceState === "recording"
                        text: AgentService.voiceFollowUpListening
                            ? ("0:0" + AgentService.voiceFollowUpRemaining)
                            : (Math.floor(AgentService.voiceSeconds / 60) + ":" + ("0" + AgentService.voiceSeconds % 60).slice(-2))
                        color: AgentService.voiceFollowUpListening ? "#22c55e" : AgentTheme.error
                        font.pixelSize: Theme.fontSizeSmall; isMonospace: true
                        Layout.alignment: Qt.AlignVCenter
                    }

                    // Speech output (TTS) toggle / barge-in stop button.
                    Rectangle {
                        id: ttsButton
                        visible: AgentService.ttsBackend !== "off"
                        width: toolbarWrap.tbBtnSize; height: width; radius: height / 2
                        Layout.preferredWidth: width; Layout.preferredHeight: height
                        Layout.minimumWidth: width; Layout.maximumWidth: width
                        Layout.alignment: Qt.AlignVCenter
                        color: AgentService.ttsSpeaking ? AgentTheme.primary
                            : (!AgentService.ttsMuted ? Theme.withAlpha(AgentTheme.primary, ttsBtnArea.containsMouse ? 0.24 : 0.14)
                               : (ttsBtnArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent"))

                        Rectangle {
                            visible: AgentService.ttsSpeaking
                            anchors.centerIn: parent
                            width: parent.width + chatRoot.gap; height: width; radius: width / 2
                            color: "transparent"
                            border.width: 2; border.color: AgentTheme.primary
                            SequentialAnimation on opacity {
                                running: AgentService.ttsSpeaking; loops: Animation.Infinite
                                NumberAnimation { from: 0.65; to: 0.12; duration: 750; easing.type: Easing.InOutSine }
                                NumberAnimation { from: 0.12; to: 0.65; duration: 750; easing.type: Easing.InOutSine }
                            }
                        }

                        DankIcon {
                            anchors.centerIn: parent
                            name: AgentService.ttsSpeaking ? "graphic_eq" : (AgentService.ttsMuted ? "volume_off" : "volume_up")
                            color: AgentService.ttsSpeaking ? AgentTheme.primaryText
                                : (!AgentService.ttsMuted ? AgentTheme.accentOnTint : AgentTheme.surfaceVariantText)
                            size: toolbarWrap.tbIconMedium
                        }

                        MouseArea {
                            id: ttsBtnArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: AgentService.toggleTtsMute()
                        }

                        TipArea {
                            text: AgentService.tr(AgentService.ttsSpeaking ? "tip.ttsStop"
                                : (AgentService.ttsMuted ? "tip.ttsMuted" : "tip.ttsOn"))
                        }
                    }

                    // Attaches a shot of the focused window to the next message,
                    // so the agent can see what the other side is showing.
                    Rectangle {
                        id: shotButton
                        visible: !AgentService.busy
                        width: toolbarWrap.tbBtnSize; height: width; radius: height / 2
                        Layout.preferredWidth: width; Layout.preferredHeight: height
                        Layout.minimumWidth: width; Layout.maximumWidth: width
                        Layout.alignment: Qt.AlignVCenter
                        readonly property bool armed: AgentService.pendingAttachments.some(function(a) { return a.kind === "shot"; })
                        color: armed ? Theme.withAlpha(AgentTheme.primary, 0.15)
                            : (shotBtnArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent")

                        DankIcon {
                            anchors.centerIn: parent
                            name: "photo_camera"
                            color: shotButton.armed ? AgentTheme.primary : AgentTheme.surfaceVariantText
                            size: toolbarWrap.tbIconMedium
                        }

                        MouseArea {
                            id: shotBtnArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: AgentService.captureWindow()
                        }

                        TipArea { text: AgentService.tr("tip.screenshot") }
                    }

                    // Listens to the speakers instead of the microphone — for
                    // transcribing the other side of a call when headphones keep
                    // them out of the mic.
                    CaptureButton {
                        source: "output"
                        idleIcon: "hearing"
                        tip: AgentService.tr("tip.listenOutput")
                        buttonDimension: toolbarWrap.tbBtnSize
                        iconDimension: toolbarWrap.tbIconMedium
                        Layout.alignment: Qt.AlignVCenter
                    }

                    CaptureButton {
                        source: "mic"
                        idleIcon: "mic"
                        tip: AgentService.tr(AgentService.voiceMicMode === "dialog" ? "tip.micDialog" : "tip.mic")
                        buttonDimension: toolbarWrap.tbBtnSize
                        iconDimension: toolbarWrap.tbIconMedium
                        Layout.alignment: Qt.AlignVCenter
                    }

                    // Dedicated two-way voice dialog button when mic stays in dictation mode.
                    CaptureButton {
                        source: "mic"
                        isDialogButton: true
                        idleIcon: "graphic_eq"
                        tip: AgentService.tr("tip.voiceDialog")
                        visible: AgentService.voiceMicMode === "dictate" && (!AgentService.busy || recording || transcribing)
                        buttonDimension: toolbarWrap.tbBtnSize
                        iconDimension: toolbarWrap.tbIconMedium
                        Layout.alignment: Qt.AlignVCenter
                    }

                    // While the agent works it is the stop button, as in ChatGPT: the
                    // button itself shows that an answer is on its way.
                    Rectangle {
                        id: sendButton
                        width: toolbarWrap.tbBtnSize; height: width; radius: height / 2
                        Layout.preferredWidth: width; Layout.preferredHeight: height
                        Layout.minimumWidth: width; Layout.maximumWidth: width
                        Layout.alignment: Qt.AlignVCenter
                        // Attachments alone can be sent too, as with Enter.
                        property bool canSend: inputField.text.trim().length > 0 || AgentService.pendingAttachments.length > 0
                        readonly property bool lit: (AgentService.busy && !AgentService.loadingSession) || canSend
                        color: !lit ? Theme.withAlpha(AgentTheme.surfaceVariant, 0.2)
                            : (AgentService.busy && sendArea.containsMouse ? Qt.darker(AgentTheme.primary, 1.25) : AgentTheme.primary)

                        // A ring breathing around the stop button.
                        Rectangle {
                            visible: AgentService.busy
                            anchors.centerIn: parent
                            width: parent.width + chatRoot.gap; height: width; radius: width / 2
                            color: "transparent"
                            border.width: 2; border.color: AgentTheme.primary
                            SequentialAnimation on opacity {
                                running: AgentService.busy; loops: Animation.Infinite
                                NumberAnimation { from: 0.6; to: 0.1; duration: 900; easing.type: Easing.InOutSine }
                                NumberAnimation { from: 0.1; to: 0.6; duration: 900; easing.type: Easing.InOutSine }
                            }
                        }

                        DankIcon {
                            anchors.centerIn: parent
                            name: AgentService.busy ? "stop" : "arrow_upward"
                            filled: AgentService.busy
                            color: sendButton.lit ? AgentTheme.primaryText : AgentTheme.surfaceVariantText
                            size: toolbarWrap.tbIconMedium
                        }
                        MouseArea {
                            id: sendArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: sendButton.lit ? Qt.PointingHandCursor : Qt.ArrowCursor
                            // The second click of a double-click on Send must not stop
                            // the answer it has just asked for.
                            property double sentAt: 0
                            onClicked: {
                                if (AgentService.busy) {
                                    if (Date.now() - sentAt > 500) AgentService.cancelRequest();
                                } else if (sendButton.canSend) {
                                    sentAt = Date.now();
                                    sendCurrentMessage();
                                }
                            }
                        }
                        TipArea { text: AgentService.tr(AgentService.busy ? "tip.stop" : "tip.send") }
                    }
                }
            }

            // Status while the agent works, cost and tokens of the last answer after it;
            // a line of its own so a long text can never push the toolbar buttons out.
            // Folded, only a strip with the grab handle is left, as on a phone's bottom
            // sheet. An error still unfolds it while it is shown.
            Item {
                id: statusLine
                Layout.fillWidth: true
                Layout.preferredHeight: visible ? (folded ? Theme.spacingS + Theme.spacingXXS : chatRoot.rowHeight) : 0
                readonly property string problem: AgentService.voiceError || AgentService.attachError || (AgentService.wakeState === "error" ? AgentService.wakeError : "")
                readonly property bool voiceActive: AgentService.voiceState !== "idle" || AgentService.ttsSpeaking || AgentService.wakeListeningActive
                readonly property bool folded: AgentService.statusLineCollapsed && problem === "" && !voiceActive
                visible: AgentService.busy || voiceActive || problem !== "" || AgentService.lastCost !== "" || AgentService.sessionName !== ""

                // The handle that folds and unfolds the line; the clickable area is
                // wider and taller than the bar itself.
                MouseArea {
                    id: foldArea
                    visible: statusLine.problem === ""
                    width: Theme.iconSizeLarge * 2; height: Theme.spacingS + Theme.spacingXXS
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottom: parent.bottom
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: AgentService.setStatusLineCollapsed(!AgentService.statusLineCollapsed)

                    Rectangle {
                        anchors.centerIn: parent
                        width: chatRoot.controlSize; height: 3; radius: height / 2
                        color: Theme.withAlpha(AgentTheme.surfaceVariantText, foldArea.containsMouse ? 0.9 : 0.35)
                    }

                    TipArea { text: AgentService.tr(statusLine.folded ? "tip.statusExpand" : "tip.statusCollapse") }
                }

                RowLayout {
                    id: statusRow
                    visible: !statusLine.folded
                    anchors.fill: parent; anchors.leftMargin: Theme.spacingL + Theme.spacingXXS; anchors.rightMargin: Theme.spacingL + Theme.spacingXXS
                    anchors.topMargin: Theme.spacingXXS; anchors.bottomMargin: Theme.spacingS + Theme.spacingXXS; spacing: chatRoot.gap

                    Rectangle {
                        visible: AgentService.busy || statusLine.voiceActive
                        width: chatRoot.gap; height: width; radius: height / 2
                        Layout.alignment: Qt.AlignVCenter
                        color: AgentService.voiceFollowUpListening ? "#22c55e"
                            : ((AgentService.voiceState === "recording" || AgentService.wakeListeningActive) ? AgentTheme.error : AgentTheme.primary)
                        SequentialAnimation on opacity {
                            running: AgentService.busy || statusLine.voiceActive; loops: Animation.Infinite
                            NumberAnimation { to: 0.2; duration: 600; easing.type: Easing.InOutSine }
                            NumberAnimation { to: 1.0; duration: 600; easing.type: Easing.InOutSine }
                        }
                    }

                    StyledText {
                        text: {
                            if (AgentService.wakeListeningActive)
                                return AgentService.tr("status.wakeListening");
                            if (AgentService.voiceState === "recording") {
                                if (AgentService.voiceFollowUpListening)
                                    return AgentService.tr("status.followUp", { s: AgentService.voiceFollowUpRemaining });
                                return AgentService.tr((AgentService.voiceSource === "mic" && AgentService.voiceSilenceStop)
                                    ? "status.listening" : "status.listeningManual");
                            }
                            if (AgentService.voiceState === "transcribing")
                                return AgentService.tr("status.transcribing");
                            if (AgentService.ttsSpeaking && !AgentService.busy)
                                return AgentService.tr("status.speaking", { engine: AgentService.ttsActiveEngine || AgentService._ttsEngineDisplay(AgentService.ttsBackend) });
                            if (AgentService.busy)
                                return AgentService.statusText;
                            return statusLine.problem || AgentService.lastCost;
                        }
                        color: (AgentService.busy || statusLine.voiceActive) ? AgentTheme.surfaceVariantText
                            : (statusLine.problem !== "" ? AgentTheme.error : Theme.withAlpha(AgentTheme.surfaceVariantText, 0.6))
                        font.pixelSize: Theme.fontSizeSmall
                        elide: Text.ElideRight
                        Layout.fillWidth: true; Layout.alignment: Qt.AlignVCenter
                    }

                    // Which agent CLI this chat runs on: with several providers
                    // the same chat can be from any of them, and the sessions of
                    // one are invisible in another.
                    StyledText {
                        id: providerNameText
                        visible: AgentService.providerKnown && AgentService.provider.title !== ""
                        text: AgentService.providerKnown ? AgentService.provider.title : AgentService.providerId
                        color: Theme.withAlpha(AgentTheme.surfaceVariantText, 0.6)
                        font.pixelSize: Theme.fontSizeSmall
                        elide: Text.ElideRight
                        wrapMode: Text.NoWrap
                        maximumLineCount: 1
                        horizontalAlignment: Text.AlignRight
                        Layout.maximumWidth: statusLine.width * 0.3
                        Layout.alignment: Qt.AlignVCenter
                    }

                    // Session name in the corner, as the Claude Code CLI shows it.
                    StyledText {
                        id: sessionNameText
                        visible: AgentService.sessionName !== ""
                        text: AgentService.sessionName
                        color: Theme.withAlpha(AgentTheme.surfaceVariantText, 0.6)
                        font.pixelSize: Theme.fontSizeSmall
                        elide: Text.ElideRight
                        wrapMode: Text.NoWrap
                        maximumLineCount: 1
                        horizontalAlignment: Text.AlignRight
                        Layout.maximumWidth: statusLine.width * 0.45
                        Layout.alignment: Qt.AlignVCenter
                        TipArea { text: sessionNameText.truncated ? AgentService.sessionName : "" }
                    }

                }
            }
        }
    }

    // Above the input card and its dropdowns, so it is never clipped by them.
    Rectangle {
        id: tipBubble
        visible: chatRoot.tipText !== ""
        z: 50

        width: tipLabel.implicitWidth + Theme.spacingL
        height: tipLabel.implicitHeight + Theme.spacingS + Theme.spacingXXS
        radius: Theme.cornerRadius / 2
        color: AgentTheme.surfaceContainerHighest
        border.width: 1
        border.color: Theme.withAlpha(AgentTheme.outlineVariant, 0.6)

        x: Math.max(Theme.spacingXS, Math.min(chatRoot.width - width - Theme.spacingXS, chatRoot.tipCenterX - width / 2))
        y: chatRoot.tipTopY - height - chatRoot.gap

        StyledText {
            id: tipLabel
            anchors.centerIn: parent
            text: chatRoot.tipText
            font.pixelSize: Theme.fontSizeSmall
            color: AgentTheme.surfaceText
        }
    }

    // --- Neon rims (behind the cards they outline) ---
    NeonBorder { target: inputCard; radius: Theme.cornerRadius + Theme.spacingS; ring: chatRoot.glassOn || chatRoot.panelAlpha < 0.99 }
    NeonBorder { target: modelDropdown; radius: Theme.cornerRadius; glowOpacity: 0.45 }
    NeonBorder { target: effortDropdown; radius: Theme.cornerRadius; glowOpacity: 0.45 }
    NeonBorder { target: historyDropdown; radius: Theme.cornerRadius; glowOpacity: 0.45 }

    // --- Model Dropdown (outside input card, z on top) ---
    Rectangle {
        id: modelDropdown; visible: false
        anchors.bottom: inputCard.top; anchors.bottomMargin: chatRoot.gap
        anchors.left: inputCard.left; anchors.leftMargin: Theme.spacingS
        // A provider with a long catalog (CVC, a gateway) has more models than fit
        // on the screen, so the list is scrollable and its height is capped by
        // the space above the input card. The height comes from the number of
        // models, not from the list's contentHeight: the list fills the
        // dropdown, so its contentHeight would be a circular dependency.
        width: Math.min(chatRoot.width - Theme.spacingL, chatRoot.menuWidth)
        height: AgentService.modelsError !== ""
                 ? chatRoot.rowHeight + Theme.spacingS
                 : Math.min(AgentService.models.length * chatRoot.rowHeight + Theme.spacingS,
                            chatRoot.menuMaxHeight)
        radius: Theme.cornerRadius
        color: AgentTheme.surfaceContainerHighest
        z: 20
        clip: true

        onVisibleChanged: {
            if (!visible) return;
            // Open on the model that is chosen — with a hundred rows the current
            // one is usually off-screen.
            Qt.callLater(function() {
                var i = AgentService.currentModelIndex();
                if (i >= 0) modelList.positionViewAtIndex(i, ListView.Contain);
            });
        }

        DankListView {
            id: modelList
            anchors.fill: parent
            anchors.topMargin: Theme.spacingXS
            anchors.bottomMargin: Theme.spacingXS
            clip: true
            spacing: 0
            // The catalog could not be read: the reason is shown in place of
            // the list, not another provider's models.
            visible: AgentService.modelsError === ""
            model: AgentService.models
            delegate: Rectangle {
                width: modelList.width; height: chatRoot.rowHeight; radius: Theme.cornerRadius - Theme.spacingXS
                color: optArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent"
                RowLayout {
                    anchors.fill: parent; anchors.leftMargin: Theme.spacingM; anchors.rightMargin: Theme.spacingM; spacing: chatRoot.gap
                    // The full name, with the vendor in front of it — the list has
                    // room for it, the chip has not.
                    StyledText {
                        text: modelData.label
                        elide: Text.ElideRight
                        Layout.maximumWidth: Math.floor(modelList.width * 0.55)
                        font.pixelSize: Theme.fontSizeSmall
                        font.weight: AgentService.isCurrentModel(modelData) ? Font.Bold : Font.Normal
                        color: AgentService.isCurrentModel(modelData) ? AgentTheme.surfaceText : AgentTheme.surfaceVariantText
                    }
                    StyledText {
                        text: AgentService.modelDesc(modelData)
                        elide: Text.ElideRight
                        Layout.maximumWidth: Math.floor(modelList.width * 0.35)
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.withAlpha(AgentTheme.surfaceVariantText, 0.5)
                    }
                    Item { Layout.fillWidth: true }
                    DankIcon { visible: AgentService.isCurrentModel(modelData); name: "check"; color: AgentTheme.primary; size: chatRoot.iconSmall }
                }
                MouseArea {
                    id: optArea; anchors.fill: parent; hoverEnabled: true
                    onClicked: { AgentService.chooseModel(modelData.id); modelDropdown.visible = false; }
                    // The wheel is handled here: under Quickshell on Wayland the
                    // WheelHandler of the list never receives it (the same
                    // reason the chat uses a MouseArea for Ctrl+wheel).
                    onWheel: function(wheel) {
                        modelList.contentY -= wheel.angleDelta.y / 120 * chatRoot.rowHeight;
                        wheel.accepted = true;
                    }
                }
            }
        }

        // The catalog could not be read — the reason instead of the list.
        StyledText {
            anchors.fill: parent
            anchors.margins: Theme.spacingM
            visible: AgentService.modelsError !== ""
            text: AgentService.modelsError
            wrapMode: Text.WordWrap
            verticalAlignment: Text.AlignVCenter
            font.pixelSize: Theme.fontSizeSmall
            color: AgentTheme.surfaceVariantText
        }
    }

    // --- Working directory popup ---
    Rectangle {
        id: workDirPopup; visible: false
        property real leftOffset: Theme.spacingS
        property bool missing: false
        anchors.bottom: inputCard.top; anchors.bottomMargin: chatRoot.gap
        x: Math.max(Theme.spacingS, Math.min(leftOffset, chatRoot.width - width - Theme.spacingS))
        width: Math.min(chatRoot.width - Theme.spacingL, chatRoot.workDirPopupWidth); height: wdCol.implicitHeight + Theme.spacingXL; radius: Theme.cornerRadius
        color: AgentTheme.surfaceContainerHighest
        z: 20

        function open() { missing = false; wdInput.text = AgentService.customWorkDir; wdInput.forceActiveFocus(); wdInput.selectAll(); }
        function close() { visible = false; inputField.forceActiveFocus(); }
        function apply(path) {
            AgentService.chooseWorkDir(path, function(ok) {
                workDirPopup.missing = !ok;
                if (ok) workDirPopup.close();
            });
        }

        Column {
            id: wdCol
            anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
            anchors.margins: Theme.spacingM; spacing: Theme.spacingS

            StyledText { text: AgentService.tr("workdir.title"); font.pixelSize: Theme.fontSizeSmall; font.weight: Font.Bold; color: AgentTheme.surfaceText }

            Row {
                width: parent.width; spacing: chatRoot.gap
                DankTextField {
                    id: wdInput
                    width: parent.width - chatRoot.fieldHeight - chatRoot.gap; height: chatRoot.fieldHeight
                    topPadding: 0; bottomPadding: 0
                    cornerRadius: Math.max(0, Theme.cornerRadius - Theme.spacingXXS)
                    placeholderText: AgentService.tr("workdir.placeholder")
                    font.pixelSize: Theme.fontSizeSmall
                    textColor: AgentTheme.surfaceText
                    backgroundColor: Theme.withAlpha(AgentTheme.surfaceVariant, 0.3)
                    placeholderColor: Theme.withAlpha(AgentTheme.surfaceVariantText, 0.5)
                    normalBorderColor: workDirPopup.missing ? AgentTheme.error : "transparent"
                    focusedBorderColor: workDirPopup.missing ? AgentTheme.error : AgentTheme.primary
                    focusedBorderWidth: 1
                    keyForwardTargets: [wdKeys]
                    onTextEdited: workDirPopup.missing = false
                    onAccepted: workDirPopup.apply(text)
                    Item {
                        id: wdKeys
                        Keys.onEscapePressed: function(event) { event.accepted = true; workDirPopup.close(); }
                    }
                }
                Rectangle {
                    width: chatRoot.fieldHeight; height: width; radius: Theme.cornerRadius - Theme.spacingXXS
                    color: pickArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.5) : Theme.withAlpha(AgentTheme.surfaceVariant, 0.3)
                    DankIcon { anchors.centerIn: parent; name: "folder_open"; color: AgentTheme.surfaceText; size: chatRoot.iconMedium }
                    MouseArea {
                        id: pickArea; anchors.fill: parent; hoverEnabled: true
                        onClicked: AgentService.pickWorkDir(function(path) { wdInput.text = path; workDirPopup.apply(path); })
                    }
                    TipArea { text: AgentService.tr("tip.workDirPick") }
                }
            }

            Column {
                id: recentCol
                width: parent.width; spacing: Theme.spacingXXS
                visible: AgentService.recentWorkDirs.length > 0

                StyledText { text: AgentService.tr("workdir.recent"); font.pixelSize: Theme.fontSizeSmall; color: AgentTheme.surfaceVariantText }

                Repeater {
                    model: AgentService.recentWorkDirs
                    delegate: Rectangle {
                        id: recentRow
                        width: recentCol.width; height: chatRoot.rowHeight - Theme.spacingXXS; radius: Theme.cornerRadius - Theme.spacingXS
                        color: recentArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.3)
                            : (modelData === AgentService.customWorkDir ? Theme.withAlpha(AgentTheme.primary, 0.12) : "transparent")
                        MouseArea { id: recentArea; anchors.fill: parent; hoverEnabled: true; onClicked: { wdInput.text = modelData; workDirPopup.apply(modelData); } }
                        RowLayout {
                            anchors.fill: parent; anchors.leftMargin: Theme.spacingS; anchors.rightMargin: Theme.spacingXS; spacing: Theme.spacingS
                            DankIcon { name: "folder"; size: Theme.iconSizeSmall; color: modelData === AgentService.customWorkDir ? AgentTheme.primary : AgentTheme.surfaceVariantText }
                            StyledText {
                                text: modelData.indexOf(AgentService.homeDir + "/") === 0 ? "~" + modelData.substring(AgentService.homeDir.length) : modelData
                                font.pixelSize: Theme.fontSizeSmall; color: AgentTheme.surfaceText
                                elide: Text.ElideLeft; Layout.fillWidth: true
                            }
                            Rectangle {
                                Layout.preferredWidth: chatRoot.miniButtonSize + Theme.spacingXXS; Layout.preferredHeight: chatRoot.miniButtonSize + Theme.spacingXXS; radius: height / 2
                                // Same look as the delete button of the history list.
                                color: forgetArea.containsMouse ? Theme.withAlpha(AgentTheme.danger, 0.2) : "transparent"
                                opacity: forgetArea.containsMouse ? 1 : (recentArea.containsMouse ? 0.9 : 0.45)
                                DankIcon { anchors.centerIn: parent; name: "close"; size: chatRoot.iconTiny; color: forgetArea.containsMouse ? AgentTheme.danger : AgentTheme.surfaceVariantText }
                                MouseArea { id: forgetArea; anchors.fill: parent; hoverEnabled: true; onClicked: AgentService.forgetWorkDir(modelData) }
                                TipArea { text: AgentService.tr("workdir.forget") }
                            }
                        }
                    }
                }
            }

            StyledText {
                visible: workDirPopup.missing; text: AgentService.tr("workdir.missing")
                font.pixelSize: Theme.fontSizeSmall; color: AgentTheme.error
            }

            Row {
                width: parent.width; spacing: Theme.spacingS
                layoutDirection: Qt.RightToLeft
                Rectangle {
                    width: applyText.implicitWidth + Theme.spacingXL + Theme.spacingXS; height: chatRoot.controlSize; radius: height / 2
                    color: applyArea.containsMouse ? AgentTheme.primary : Theme.withAlpha(AgentTheme.primary, 0.8)
                    StyledText { id: applyText; anchors.centerIn: parent; text: AgentService.tr("workdir.apply"); font.pixelSize: Theme.fontSizeSmall; font.weight: Font.Bold; color: AgentTheme.primaryText }
                    MouseArea { id: applyArea; anchors.fill: parent; hoverEnabled: true; onClicked: workDirPopup.apply(wdInput.text) }
                }
                Rectangle {
                    visible: AgentService.customWorkDir !== ""
                    width: resetText.implicitWidth + Theme.spacingXL + Theme.spacingXS; height: chatRoot.controlSize; radius: height / 2
                    color: resetArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.5) : Theme.withAlpha(AgentTheme.surfaceVariant, 0.25)
                    StyledText { id: resetText; anchors.centerIn: parent; text: AgentService.tr("workdir.reset"); font.pixelSize: Theme.fontSizeSmall; color: AgentTheme.surfaceText }
                    MouseArea { id: resetArea; anchors.fill: parent; hoverEnabled: true; onClicked: workDirPopup.apply("") }
                }
            }
        }
    }

    // --- Effort Dropdown (levels come from the selected model) ---
    Rectangle {
        id: effortDropdown; visible: false
        property real leftOffset: Theme.spacingS
        anchors.bottom: inputCard.top; anchors.bottomMargin: chatRoot.gap
        anchors.left: inputCard.left; anchors.leftMargin: Math.max(Theme.spacingS, Math.min(leftOffset, chatRoot.width - width - Theme.spacingS))
        width: Math.min(chatRoot.width - Theme.spacingL, chatRoot.effortMenuWidth); height: effortCol.height + Theme.spacingS; radius: Theme.cornerRadius
        color: AgentTheme.surfaceContainerHighest
        z: 20

        Column {
            id: effortCol; anchors.top: parent.top; anchors.topMargin: Theme.spacingXS
            anchors.left: parent.left; anchors.right: parent.right
            Repeater {
                model: [""].concat(AgentService.effortLevels)
                Rectangle {
                    width: effortCol.width; height: chatRoot.rowHeight; radius: Theme.cornerRadius - Theme.spacingXS
                    color: effArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent"
                    RowLayout {
                        anchors.fill: parent; anchors.leftMargin: Theme.spacingM; anchors.rightMargin: Theme.spacingM; spacing: chatRoot.gap
                        StyledText { text: AgentService.tr("effort." + (modelData || "auto")); font.pixelSize: Theme.fontSizeSmall; font.weight: AgentService.activeEffort === modelData ? Font.Bold : Font.Normal; color: AgentService.activeEffort === modelData ? AgentTheme.surfaceText : AgentTheme.surfaceVariantText }
                        Item { Layout.fillWidth: true }
                        DankIcon { visible: AgentService.activeEffort === modelData; name: "check"; color: AgentTheme.primary; size: chatRoot.iconSmall }
                    }
                    MouseArea { id: effArea; anchors.fill: parent; hoverEnabled: true; onClicked: { AgentService.chooseEffort(modelData); effortDropdown.visible = false; } }
                }
            }
        }
    }

    // --- History Dropdown (outside input card, z on top) ---
    Rectangle {
        id: historyDropdown; visible: false
        anchors.bottom: inputCard.top; anchors.bottomMargin: chatRoot.gap
        anchors.left: parent.left; anchors.right: parent.right
        anchors.top: parent.top; anchors.topMargin: Theme.spacingS
        radius: Theme.cornerRadius; clip: true
        color: AgentTheme.surfaceContainerHighest
        z: 20

        StyledText {
            visible: AgentService.history.length === 0
            text: AgentService.tr("history.empty"); color: AgentTheme.surfaceVariantText; font.pixelSize: Theme.fontSizeSmall
            anchors.centerIn: parent
        }

        // Clears every stored conversation — behind a confirmation, like the
        // per-row crosses.
        Rectangle {
            id: clearAllButton
            // Rows from other folders are listed too, but this action only
            // touches the current one; without a row here it would do nothing.
            visible: AgentService.history.some(function(row) {
                return !row.workDir || row.workDir === AgentService.workDir;
            })
            anchors.top: parent.top; anchors.right: parent.right
            anchors.topMargin: chatRoot.gap; anchors.rightMargin: Theme.spacingS
            width: clearAllRow.width + Theme.spacingL; height: Theme.iconSize; radius: Theme.cornerRadius
            z: 2
            color: clearAllArea.containsMouse ? Theme.withAlpha(AgentTheme.danger, 0.15) : "transparent"
            border.width: 1
            border.color: Theme.withAlpha(AgentTheme.outlineVariant, 0.5)

            Row {
                id: clearAllRow
                anchors.centerIn: parent
                spacing: Theme.spacingXS
                DankIcon {
                    name: "delete"; size: chatRoot.iconTiny
                    color: clearAllArea.containsMouse ? (AgentTheme.danger) : AgentTheme.surfaceVariantText
                    anchors.verticalCenter: parent.verticalCenter
                }
                StyledText {
                    text: AgentService.tr("history.clearAll"); font.pixelSize: Theme.fontSizeSmall
                    color: clearAllArea.containsMouse ? (AgentTheme.danger) : AgentTheme.surfaceVariantText
                    anchors.verticalCenter: parent.verticalCenter
                }
            }

            MouseArea {
                id: clearAllArea
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: chatRoot.askDeleteAll()
            }
        }

        DankListView {
            id: historyList
            anchors.fill: parent; anchors.margins: Theme.spacingXS; anchors.topMargin: chatRoot.fieldHeight; clip: true; spacing: 0
            visible: AgentService.history.length > 0
            model: AgentService.history
            delegate: Rectangle {
                id: historyRow
                // Inline rename: Enter saves, Esc or clicking away cancels.
                property bool editing: false
                function finishEdit(save) {
                    if (!editing) return;
                    editing = false;
                    if (save && renameInput.text.trim() !== modelData.title) AgentService.renameSession(modelData.id, renameInput.text);
                }
                width: historyList.width; height: chatRoot.rowHeight + Theme.spacingXS; radius: Theme.cornerRadius - Theme.spacingXS; clip: true
                color: hArea.containsMouse || editing ? Theme.withAlpha(AgentTheme.hoverTint, 0.3) : "transparent"
                // Registry-backed providers list sessions from every directory
                // (--all-dirs): a row from another one is marked, and its
                // tooltip carries the full path — the compound identity.
                readonly property bool otherDir: modelData.workDir !== undefined
                    && modelData.workDir !== "" && modelData.workDir !== AgentService.workDir
                RowLayout {
                    anchors.fill: parent; anchors.leftMargin: Theme.spacingM; anchors.rightMargin: Theme.spacingS; spacing: Theme.spacingS
                    RowLayout {
                        visible: !historyRow.editing
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        spacing: Theme.spacingXS
                        DankIcon {
                            visible: historyRow.otherDir
                            name: "folder_open"; size: chatRoot.iconTiny
                            color: AgentTheme.surfaceVariantText
                        }
                        StyledText {
                            text: String(modelData.title || "Chat").replace(/\s+/g, " ").trim()
                            font.pixelSize: Theme.fontSizeSmall
                            color: AgentTheme.surfaceText
                            elide: Text.ElideRight
                            wrapMode: Text.NoWrap
                            maximumLineCount: 1
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                        }
                    }
                    DankTextField {
                        id: renameInput
                        visible: historyRow.editing
                        Layout.fillWidth: true; Layout.preferredHeight: chatRoot.controlSize
                        topPadding: 0; bottomPadding: 0
                        cornerRadius: Math.max(0, Theme.cornerRadius - Theme.spacingXS)
                        font.pixelSize: Theme.fontSizeSmall
                        textColor: AgentTheme.surfaceText
                        backgroundColor: Theme.withAlpha(AgentTheme.surfaceVariant, 0.3)
                        normalBorderColor: "transparent"
                        focusedBorderColor: AgentTheme.primary
                        focusedBorderWidth: 1
                        maximumLength: 100
                        keyForwardTargets: [renameKeys]
                        onAccepted: historyRow.finishEdit(true)
                        onFocusStateChanged: function(hasFocus) { if (!hasFocus) historyRow.finishEdit(false); }
                        Item {
                            id: renameKeys
                            Keys.onEscapePressed: historyRow.finishEdit(false)
                        }
                    }
                    StyledText {
                        text: { var d = new Date(modelData.date); return d.toLocaleDateString(undefined, {month:"short", day:"numeric"}) }
                        font.pixelSize: Theme.fontSizeSmall; color: AgentTheme.surfaceVariantText
                    }

                    // Above the row's own MouseArea, so it takes the click instead
                    // of opening the conversation.
                    Rectangle {
                        visible: !historyRow.editing && !historyRow.otherDir
                        Layout.preferredWidth: chatRoot.miniButtonSize; Layout.preferredHeight: chatRoot.miniButtonSize
                        radius: Theme.cornerRadius - Theme.spacingXXS
                        color: renameRowArea.containsMouse ? Theme.withAlpha(AgentTheme.primary, 0.2) : "transparent"
                        opacity: renameRowArea.containsMouse ? 1 : (hArea.containsMouse ? 0.9 : 0.45)
                        Behavior on opacity { NumberAnimation { duration: 100 } }

                        DankIcon {
                            anchors.centerIn: parent
                            name: "edit"; size: chatRoot.iconTiny
                            color: renameRowArea.containsMouse ? AgentTheme.primary : AgentTheme.surfaceVariantText
                        }

                        MouseArea {
                            id: renameRowArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                renameInput.text = modelData.title || "";
                                historyRow.editing = true;
                                renameInput.forceActiveFocus();
                                renameInput.selectAll();
                            }
                        }
                        TipArea { text: AgentService.tr("history.rename") }
                    }

                    Rectangle {
                        visible: !historyRow.editing
                        Layout.preferredWidth: chatRoot.miniButtonSize; Layout.preferredHeight: chatRoot.miniButtonSize
                        radius: Theme.cornerRadius - Theme.spacingXXS
                        color: dropRowArea.containsMouse ? Theme.withAlpha(AgentTheme.danger, 0.2) : "transparent"
                        opacity: dropRowArea.containsMouse ? 1 : (hArea.containsMouse ? 0.9 : 0.45)
                        Behavior on opacity { NumberAnimation { duration: 100 } }

                        DankIcon {
                            anchors.centerIn: parent
                            name: "close"; size: chatRoot.iconTiny
                            color: dropRowArea.containsMouse ? (AgentTheme.danger) : AgentTheme.surfaceVariantText
                        }

                        MouseArea {
                            id: dropRowArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: chatRoot.askDeleteSession(modelData.id, modelData.title || "Chat", historyRow.otherDir ? modelData.workDir : "")
                        }
                    }
                }
                MouseArea { id: hArea; anchors.fill: parent; hoverEnabled: true; z: -1; enabled: !historyRow.editing; onClicked: { if (!AgentService.resumeSession(modelData.id, modelData.workDir || "")) return; messageModel.clear(); historyDropdown.visible = false; } }
                TipArea {
                    text: (AgentService.providerKnown ? AgentService.provider.title : AgentService.providerId)
                        + (historyRow.otherDir ? "\n" + modelData.workDir + "\n" + AgentService.tr("history.foreignActions") : "")
                }
            }
        }
    }

    // --- Confirmation for deleting history ---
    // Transcripts are removed from disk with no copy anywhere, so both the
    // crosses and "Clear all" come through here first.
    property string confirmSessionId: ""
    property string confirmText: ""

    function askDeleteSession(id, title, workDir) {
        confirmSessionId = id;
        confirmText = AgentService.tr("confirm.deleteOne") + "\n\n" + title
            + (workDir ? "\n\n" + AgentService.tr("confirm.foreignDelete") + "\n" + workDir : "");
        confirmDialog.visible = true;
    }

    function askDeleteAll() {
        confirmSessionId = "";
        // Only the current folder is touched by the delete-all action; the
        // panel may also show sessions of other folders (--all-dirs), so the
        // count and the scope are stated instead of hiding the button.
        const here = AgentService.history.filter(function(row) {
            return !row.workDir || row.workDir === AgentService.workDir;
        }).length;
        confirmText = AgentService.tr("confirm.deleteAll", { n: here })
            + "\n\n" + AgentService.tr("confirm.deleteAllScope")
            + "\n" + AgentService.tr("confirm.irreversible");
        confirmDialog.visible = true;
    }

    Rectangle {
        id: confirmDialog
        visible: false
        anchors.fill: parent
        color: Theme.withAlpha(AgentTheme.shadow, 0.55)
        z: 40

        // Swallows clicks so nothing behind the dialog reacts.
        MouseArea { anchors.fill: parent; hoverEnabled: true; onClicked: confirmDialog.visible = false }

        Rectangle {
            width: Math.min(parent.width - Theme.spacingXL * 2, chatRoot.dialogWidth)
            height: confirmCol.height + Theme.spacingXL + Theme.spacingS
            anchors.centerIn: parent
            radius: Theme.cornerRadius + Theme.spacingXS
            color: AgentTheme.surfaceContainerHighest
            border.width: 1
            border.color: Theme.withAlpha(AgentTheme.outlineVariant, 0.5)

            MouseArea { anchors.fill: parent }

            Column {
                id: confirmCol
                anchors.centerIn: parent
                width: parent.width - Theme.spacingXL - Theme.spacingS
                spacing: Theme.spacingL

                StyledText {
                    width: parent.width
                    text: chatRoot.confirmText
                    wrapMode: Text.Wrap
                    color: AgentTheme.surfaceText
                    font.pixelSize: Theme.fontSizeMedium
                    horizontalAlignment: Text.AlignHCenter
                }

                Row {
                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: Theme.spacingS

                    Rectangle {
                        width: chatRoot.confirmButtonWidth; height: chatRoot.rowHeight - Theme.spacingXXS; radius: height / 2
                        color: cancelBtnArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.5) : Theme.withAlpha(AgentTheme.surfaceVariant, 0.25)
                        StyledText {
                            anchors.centerIn: parent; text: AgentService.tr("confirm.cancel")
                            font.pixelSize: Theme.fontSizeSmall; color: AgentTheme.surfaceText
                        }
                        MouseArea {
                            id: cancelBtnArea
                            anchors.fill: parent; hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: confirmDialog.visible = false
                        }
                    }

                    Rectangle {
                        width: chatRoot.confirmButtonWidth; height: chatRoot.rowHeight - Theme.spacingXXS; radius: height / 2
                        color: deleteBtnArea.containsMouse ? AgentTheme.primary : Theme.withAlpha(AgentTheme.primary, 0.8)
                        StyledText {
                            anchors.centerIn: parent; text: AgentService.tr("confirm.delete")
                            font.pixelSize: Theme.fontSizeSmall; font.weight: Font.Bold; color: AgentTheme.primaryText
                        }
                        MouseArea {
                            id: deleteBtnArea
                            anchors.fill: parent; hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                if (chatRoot.confirmSessionId === "") AgentService.deleteAllSessions();
                                else AgentService.deleteSession(chatRoot.confirmSessionId);
                                confirmDialog.visible = false;
                                messageModel.clear();
                            }
                        }
                    }
                }
            }
        }
    }

    // --- Approval of a tool call (confirm mode) ---
    Rectangle {
        id: permissionDialog
        visible: AgentService.pendingPermission !== null
        anchors.fill: parent
        color: Theme.withAlpha(AgentTheme.shadow, 0.55)
        z: 41

        // Enter allows, Esc denies; focus goes back to the input when the dialog closes.
        // Keys are ignored for a moment after a request appears (and between queued
        // requests), so an Enter typed for the input cannot approve something unseen.
        focus: visible
        property bool armed: false
        property var shownRequest: AgentService.pendingPermission
        onShownRequestChanged: { armed = false; armTimer.restart(); }
        Timer { id: armTimer; interval: 700; onTriggered: permissionDialog.armed = true }
        onVisibleChanged: { if (visible) forceActiveFocus(); else inputField.forceActiveFocus(); }
        Keys.onReturnPressed: if (armed) AgentService.respondPermission(true)
        Keys.onEnterPressed: if (armed) AgentService.respondPermission(true)
        Keys.onEscapePressed: if (armed) AgentService.respondPermission(false)

        MouseArea { anchors.fill: parent; hoverEnabled: true }

        Rectangle {
            width: Math.min(parent.width - Theme.spacingXL * 2, chatRoot.permissionDialogWidth)
            height: permCol.height + Theme.spacingXL + Theme.spacingS
            anchors.centerIn: parent
            radius: Theme.cornerRadius + Theme.spacingXS
            color: AgentTheme.surfaceContainerHighest
            border.width: 1
            border.color: Theme.withAlpha(AgentTheme.outlineVariant, 0.5)

            Column {
                id: permCol
                anchors.centerIn: parent
                width: parent.width - Theme.spacingXL - Theme.spacingS
                spacing: Theme.spacingM

                StyledText {
                    width: parent.width
                    text: AgentService.tr("permission.title")
                    wrapMode: Text.Wrap
                    color: AgentTheme.surfaceText
                    font.pixelSize: Theme.fontSizeMedium; font.weight: Font.Bold
                    horizontalAlignment: Text.AlignHCenter
                }

                Rectangle {
                    width: parent.width
                    height: Math.min(permText.implicitHeight + Theme.spacingL, chatRoot.permissionTextMaxHeight)
                    radius: Theme.cornerRadius - Theme.spacingXS
                    color: Theme.withAlpha(AgentTheme.surfaceVariant, 0.25)
                    clip: true
                    DankFlickable {
                        anchors.fill: parent
                        contentHeight: permText.implicitHeight + Theme.spacingL
                        boundsBehavior: Flickable.StopAtBounds
                        StyledText {
                            id: permText
                            x: Theme.spacingS; y: Theme.spacingS; width: parent.width - Theme.spacingL
                            text: AgentService.pendingPermission ? AgentService.pendingPermission.text : ""
                            wrapMode: Text.WrapAnywhere
                            color: AgentTheme.surfaceText
                            font.pixelSize: Theme.fontSizeSmall; isMonospace: true
                        }
                    }
                }

                Row {
                    anchors.horizontalCenter: parent.horizontalCenter
                    spacing: Theme.spacingS

                    Rectangle {
                        width: chatRoot.permissionButtonWidth; height: chatRoot.rowHeight - Theme.spacingXXS; radius: height / 2
                        color: denyArea.containsMouse ? Theme.withAlpha(AgentTheme.hoverTint, 0.5) : Theme.withAlpha(AgentTheme.surfaceVariant, 0.25)
                        StyledText {
                            anchors.centerIn: parent; text: AgentService.tr("permission.deny")
                            font.pixelSize: Theme.fontSizeSmall; color: AgentTheme.surfaceText
                        }
                        MouseArea {
                            id: denyArea
                            anchors.fill: parent; hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: AgentService.respondPermission(false)
                        }
                    }

                    Rectangle {
                        width: chatRoot.permissionButtonWidth; height: chatRoot.rowHeight - Theme.spacingXXS; radius: height / 2
                        color: allowArea.containsMouse ? AgentTheme.primary : Theme.withAlpha(AgentTheme.primary, 0.8)
                        StyledText {
                            anchors.centerIn: parent; text: AgentService.tr("permission.allow")
                            font.pixelSize: Theme.fontSizeSmall; font.weight: Font.Bold; color: AgentTheme.primaryText
                        }
                        MouseArea {
                            id: allowArea
                            anchors.fill: parent; hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: AgentService.respondPermission(true)
                        }
                    }
                }
            }
        }
    }


    // --- Live Activity Pill (floats right above inputCard while agent is busy) ---
    Rectangle {
        id: activityBar
        visible: AgentService.busy && AgentService.liveActivity !== "" && AgentService.permissionQueue.length === 0
        anchors.bottom: inputCard.top
        anchors.bottomMargin: chatRoot.gap
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.leftMargin: Theme.spacingS
        anchors.rightMargin: Theme.spacingS
        height: Math.max(chatRoot.chipSize, activityRow.implicitHeight + Theme.spacingXS * 2)
        radius: height / 2
        color: chatRoot.bubbleColor(AgentTheme.surfaceContainer, 0.78)
        border.width: 1
        border.color: Theme.withAlpha(AgentTheme.primary, 0.35)
        z: 9

        Component.onCompleted: chatRoot.glassReg(activityBar)
        Component.onDestruction: chatRoot.glassUnreg(activityBar)
        onVisibleChanged: chatRoot.bumpGlass()
        onYChanged: chatRoot.bumpGlass()
        onHeightChanged: chatRoot.bumpGlass()

        Loader {
            anchors.fill: parent
            active: chatRoot.glassOn && activityBar.visible
            sourceComponent: GlassSpecular { radius: activityBar.radius }
        }

        RowLayout {
            id: activityRow
            anchors.fill: parent
            anchors.leftMargin: Theme.spacingM
            anchors.rightMargin: Theme.spacingM
            spacing: chatRoot.gap

            Rectangle {
                width: 7
                height: 7
                radius: 3.5
                Layout.alignment: Qt.AlignVCenter
                color: AgentService.liveActivityKind === "tool" ? AgentTheme.accentOnTint : AgentTheme.primary
                SequentialAnimation on opacity {
                    running: activityBar.visible
                    loops: Animation.Infinite
                    NumberAnimation { to: 0.25; duration: 650; easing.type: Easing.InOutSine }
                    NumberAnimation { to: 1.0; duration: 650; easing.type: Easing.InOutSine }
                }
            }

            StyledText {
                id: activityLabel
                text: AgentService.liveActivity
                color: AgentTheme.surfaceText
                font.pixelSize: Theme.fontSizeSmall
                wrapMode: Text.NoWrap
                maximumLineCount: 1
                elide: Text.ElideRight
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.alignment: Qt.AlignVCenter
                TipArea { text: activityLabel.truncated ? AgentService.liveActivity : "" }
            }

            StyledText {
                visible: AgentService.liveElapsedText !== ""
                text: AgentService.liveElapsedText
                color: Theme.withAlpha(AgentTheme.surfaceVariantText, 0.75)
                font.pixelSize: Theme.fontSizeSmall - 1
                wrapMode: Text.NoWrap
                Layout.alignment: Qt.AlignVCenter
            }
        }
    }

    // --- Messages container (fills space above input / activity bar) ---
    DankFlickable {
        id: messageFlick
        anchors.top: parent.top
        anchors.bottom: activityBar.visible ? activityBar.top : inputCard.top
        anchors.bottomMargin: Theme.spacingM
        anchors.left: parent.left; anchors.right: parent.right
        anchors.leftMargin: Theme.spacingS; anchors.rightMargin: Theme.spacingS
        clip: true
        // The feed has no backdrop of its own (bubbles float over the desktop),
        // so DFlickable's edge fades would resolve to the host surface color and
        // paint an opaque full-width band at the top and bottom. Older DMS has
        // no such property, hence the guarded assignment.
        Component.onCompleted: if ("fadeEdges" in messageFlick) messageFlick.fadeEdges = false
        contentHeight: messageColumn.height
        contentWidth: width

        // Auto-scroll to bottom
        function scrollToEnd() {
            if (contentHeight > height)
                contentY = contentHeight - height;
        }

        Column {
            id: messageColumn
            width: parent.width
            spacing: chatRoot.gap

            // Spacer pushes messages to bottom
            Item {
                width: 1
                height: Math.max(0, messageFlick.height - messagesContent.height)
            }

            // Actual messages
            Column {
                id: messagesContent
                width: parent.width
                spacing: chatRoot.gap
                onYChanged: chatRoot.bumpGlass()

                Repeater {
                    model: ListModel { id: messageModel }

                    Loader {
                        width: messagesContent.width
                        sourceComponent: {
                            if (model.msgRole === "tool_status") return toolComp;
                            if (model.msgRole === "user") return userComp;
                            if (model.msgRole === "assistant") return assistantComp;
                            return null;
                        }
                        property string content: model.msgContent || ""
                        property double msgTs: model.msgTimestamp || 0
                        onYChanged: chatRoot.bumpGlass()
                    }
                }
            }
        }

        onContentHeightChanged: { Qt.callLater(scrollToEnd); chatRoot.bumpGlass(); }
        onContentYChanged: chatRoot.bumpGlass()
        onHeightChanged: chatRoot.bumpGlass()
        onWidthChanged: chatRoot.bumpGlass()
    }

    // --- Bubbles (no shadows to avoid clipping artifacts) ---
    Component {
        id: toolComp
        Item {
            height: toolBubble.height
            Rectangle {
                id: toolBubble; anchors.left: parent.left
                width: Math.min(parent.width * 0.85, toolIcon.width + toolText.implicitWidth + toolIcon.anchors.leftMargin + chatRoot.gap + toolText.anchors.rightMargin + Theme.spacingXS)
                height: chatRoot.controlSize; radius: height / 2
                color: chatRoot.glassOn ? "transparent" : Theme.withAlpha(AgentTheme.surface, chatRoot.panelAlpha)
                border.width: chatRoot.glassOn ? 0 : 1; border.color: Theme.withAlpha(AgentTheme.outlineVariant, chatRoot.panelAlpha)

                Component.onCompleted: chatRoot.glassReg(toolBubble)
                Component.onDestruction: chatRoot.glassUnreg(toolBubble)
                onWidthChanged: chatRoot.bumpGlass()

                Loader {
                    anchors.fill: parent; active: chatRoot.glassOn
                    sourceComponent: GlassTint { chat: chatRoot; bubble: toolBubble; color: Theme.withAlpha(AgentTheme.surfaceContainer, chatRoot.glassTint(0.76)) }
                }

                DankIcon {
                    id: toolIcon; name: "build"; color: AgentTheme.warning; size: chatRoot.iconTiny
                    anchors.left: parent.left; anchors.leftMargin: Theme.spacingS + Theme.spacingXXS
                    anchors.verticalCenter: parent.verticalCenter
                }

                StyledText {
                    id: toolText; text: content; color: AgentTheme.surfaceVariantText
                    font.pixelSize: Theme.fontSizeSmall; isMonospace: true
                    elide: Text.ElideRight
                    anchors.left: toolIcon.right; anchors.leftMargin: chatRoot.gap
                    anchors.right: parent.right; anchors.rightMargin: Theme.spacingS + Theme.spacingXXS
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }

    // Bubbles use TextEdit rather than Text: only TextEdit can be selected with
    // the mouse. It is read-only, so it behaves like a label that happens to be
    // selectable. The natural width is measured by a hidden Text alongside it —
    // asking TextEdit for its implicitWidth while its own width comes from the
    // bubble would be a binding loop.
    // The top and bottom margins are symmetrical (10px each). Copy chips float
    // as an overlay in the bottom right corner when hovered.
    readonly property int bubbleActionStrip: 0

    Component {
        id: userComp
        Item {
            height: uRect.height

            Text {
                id: uMetric
                visible: false
                text: content
                font.pixelSize: AgentService.bubbleFontSize
            }

            Rectangle {
                id: uRect; anchors.right: parent.right
                width: Math.min(parent.width * 0.8, uMetric.implicitWidth + chatRoot.inset * 2)
                height: uTxt.implicitHeight + 11
                radius: Theme.cornerRadius + Theme.spacingXS; color: chatRoot.glassOn ? "transparent" : Theme.withAlpha(AgentTheme.bubbleFrom, panelAlpha)
                gradient: !chatRoot.glassOn && chatRoot.bubbleGradient ? uGradient : null
                onXChanged: chatRoot.bumpGlass()

                Gradient {
                    id: uGradient
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.0; color: Theme.withAlpha(AgentTheme.bubbleFrom, chatRoot.panelAlpha) }
                    GradientStop { position: 1.0; color: Theme.withAlpha(AgentTheme.bubbleTo, chatRoot.panelAlpha) }
                }

                Component.onCompleted: chatRoot.glassReg(uRect)
                Component.onDestruction: chatRoot.glassUnreg(uRect)
                onWidthChanged: chatRoot.bumpGlass()
                onHeightChanged: chatRoot.bumpGlass()

                Loader {
                    anchors.fill: parent; active: chatRoot.glassOn
                    sourceComponent: GlassTint {
                        chat: chatRoot; bubble: uRect
                        color: Theme.withAlpha(AgentTheme.bubbleFrom, chatRoot.glassTint(0.82))
                        toColor: Theme.withAlpha(AgentTheme.bubbleTo, chatRoot.glassTint(0.82))
                    }
                }

                HoverHandler { id: uHover }

                TextEdit {
                    id: uTxt
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.leftMargin: chatRoot.inset; anchors.rightMargin: chatRoot.inset; anchors.topMargin: Theme.spacingS
                    padding: 0
                    topPadding: 0
                    bottomPadding: 0
                    text: content
                    wrapMode: TextEdit.Wrap
                    color: chatRoot.userBubbleText
                    font.pixelSize: AgentService.bubbleFontSize
                    readOnly: true
                    selectByMouse: true
                    persistentSelection: true
                    selectionColor: Theme.withAlpha(chatRoot.userBubbleText, 0.3)
                    selectedTextColor: chatRoot.userBubbleText

                    Keys.onEscapePressed: function(event) {
                        event.accepted = true;
                        uTxt.deselect();
                        inputField.forceActiveFocus();
                    }
                }

                CopyChip {
                    anchors.right: parent.right; anchors.rightMargin: Theme.spacingS
                    anchors.bottom: parent.bottom; anchors.bottomMargin: chatRoot.gap
                    opacity: uHover.hovered ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 120 } }

                    label: AgentService.tr("bubble.copyText")
                    fg: AgentTheme.bubbleFrom
                    bg: chatRoot.userBubbleText
                    copiedColor: AgentTheme.bubbleFrom
                    onRequested: chatRoot.copyToClipboard(content)
                }
            }
        }
    }

    Component {
        id: assistantComp
        Item {
            height: aRect.height

            Text {
                id: aMetric
                visible: false
                text: Md.markdownToHtml(content)
                textFormat: Text.RichText
                font.pixelSize: AgentService.bubbleFontSize
            }

            Rectangle {
                id: aRect; anchors.left: parent.left
                readonly property bool isSpeakingThis: AgentService.ttsSpeaking && msgTs > 0 && AgentService.ttsSpeakingMsgTimestamp === msgTs
                width: Math.min(parent.width * 0.85, aMetric.implicitWidth + chatRoot.inset * 2)
                height: aTxt.implicitHeight + Theme.spacingL
                radius: Theme.cornerRadius + Theme.spacingXS; color: chatRoot.glassOn ? "transparent" : Theme.withAlpha(AgentTheme.surfaceContainer, panelAlpha)
                border.width: isSpeakingThis ? 1.5 : 0
                border.color: AgentTheme.primary

                Component.onCompleted: chatRoot.glassReg(aRect)
                Component.onDestruction: chatRoot.glassUnreg(aRect)
                onWidthChanged: chatRoot.bumpGlass()
                onHeightChanged: chatRoot.bumpGlass()

                Loader {
                    anchors.fill: parent; active: chatRoot.glassOn
                    sourceComponent: GlassTint { chat: chatRoot; bubble: aRect; color: Theme.withAlpha(AgentTheme.surfaceContainer, chatRoot.glassTint(0.76)) }
                }

                HoverHandler { id: aHover }

                TextEdit {
                    id: aTxt
                    anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                    anchors.leftMargin: chatRoot.inset; anchors.rightMargin: chatRoot.inset; anchors.topMargin: Theme.spacingS
                    padding: 0
                    topPadding: 0
                    bottomPadding: 0
                    text: Md.markdownToHtml(content)
                    textFormat: TextEdit.RichText
                    wrapMode: TextEdit.Wrap
                    color: AgentTheme.surfaceText
                    font.pixelSize: AgentService.bubbleFontSize
                    readOnly: true
                    selectByMouse: true
                    persistentSelection: true
                    selectionColor: AgentTheme.primary
                    selectedTextColor: AgentTheme.primaryText

                    Keys.onEscapePressed: function(event) {
                        event.accepted = true;
                        aTxt.deselect();
                        inputField.forceActiveFocus();
                    }
                }

                Row {
                    anchors.right: parent.right; anchors.rightMargin: Theme.spacingS
                    anchors.bottom: parent.bottom; anchors.bottomMargin: chatRoot.gap
                    spacing: chatRoot.gap
                    opacity: aHover.hovered || aRect.isSpeakingThis ? 1 : 0
                    visible: opacity > 0
                    Behavior on opacity { NumberAnimation { duration: 120 } }

                    // Speak / Stop chip for this assistant bubble.
                    Rectangle {
                        id: speakChip
                        visible: AgentService.ttsBackend !== "off"
                        width: speakChipRow.width + (aRect.isSpeakingThis ? Theme.spacingM : Theme.spacingS)
                        height: chatRoot.iconMedium
                        radius: height / 2
                        color: aRect.isSpeakingThis ? AgentTheme.primary
                            : (speakChipArea.containsMouse ? Theme.withAlpha(AgentTheme.primary, 0.28) : Theme.withAlpha(AgentTheme.primary, 0.16))
                        border.width: 1
                        border.color: aRect.isSpeakingThis ? AgentTheme.primary : Theme.withAlpha(AgentTheme.primary, 0.5)

                        Row {
                            id: speakChipRow
                            anchors.centerIn: parent
                            spacing: Theme.spacingXXS
                            DankIcon {
                                name: aRect.isSpeakingThis ? "stop" : "volume_up"
                                size: chatRoot.iconTiny
                                color: aRect.isSpeakingThis ? AgentTheme.primaryText : AgentTheme.accentOnTint
                                anchors.verticalCenter: parent.verticalCenter
                            }
                            StyledText {
                                visible: aRect.isSpeakingThis
                                text: AgentService.tr("bubble.stopSpeak")
                                font.pixelSize: Theme.fontSizeSmall
                                color: AgentTheme.primaryText
                                anchors.verticalCenter: parent.verticalCenter
                            }
                        }

                        MouseArea {
                            id: speakChipArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                if (aRect.isSpeakingThis) AgentService.stopTts(true);
                                else AgentService.speakMessage(content, msgTs);
                                inputField.forceActiveFocus();
                            }
                        }

                        TipArea { text: AgentService.tr(aRect.isSpeakingThis ? "tip.bubbleStop" : "tip.bubbleSpeak") }
                    }

                    // "md" keeps what the agent actually sent — headings, bold,
                    // fenced code. "Text" is what the bubble shows, without markup.
                    CopyChip {
                        label: AgentService.tr("bubble.copyMarkdown")
                        onRequested: chatRoot.copyToClipboard(content)
                    }

                    CopyChip {
                        label: AgentService.tr("bubble.copyText")
                        onRequested: chatRoot.copyToClipboard(aTxt.getText(0, aTxt.length))
                    }
                }
            }
        }
    }

    function sendCurrentMessage() {
        var text = inputField.text.trim();
        var items = AgentService.pendingAttachments;
        if ((!text && items.length === 0) || AgentService.busy) return;

        // Attachments reach the agent as paths it opens itself. Screenshots and
        // chosen files are worded differently: one is "what is on screen", the
        // other is a file, and the agent should not confuse them.
        var sent = text;
        if (items.length > 0) {
            var shots = [], files = [];
            for (var i = 0; i < items.length; i++)
                (items[i].kind === "shot" ? shots : files).push(items[i].path);

            var lines = [];
            if (shots.length > 0)
                lines.push(AgentService.tr(shots.length === 1 ? "prompt.oneImage" : "prompt.manyImages",
                                           { paths: shots.join(", ") }));
            if (files.length > 0)
                lines.push(AgentService.tr(files.length === 1 ? "prompt.oneFile" : "prompt.manyFiles",
                                           { paths: files.join(", ") }));

            sent = lines.join("\n") + (text ? "\n\n" + text : "");
        }

        inputField.text = "";
        AgentService.clearAttachments(true);
        AgentService.sendMessage(sent);
    }

    function loadMessages() {
        var msgs = AgentService.messages;
        for (var i = 0; i < msgs.length; i++) {
            var m = msgs[i];
            if (m.role === "tool" || m.role === "tool_result") continue;
            messageModel.append({ msgRole: m.role, msgContent: m.content || "", msgTimestamp: m.timestamp || 0 });
        }
    }

    // The directory switch empties the service's conversation; the feed follows.
    Connections {
        target: AgentService
        function onCustomWorkDirChanged() { chatRoot.reloadMessages(); AgentService.clearAttachments(false); }
    }

    function reloadMessages() {
        messageModel.clear();
        loadMessages();
        inputField.forceActiveFocus();
    }

    // Ctrl + left button drag over any part of the chat. A press without Ctrl is
    // handed on, so clicks, text selection and the buttons work as before. Ctrl is
    // only seen while the window has keyboard focus, which the chat normally has.
    MouseArea {
        id: dragArea
        anchors.fill: parent
        z: 99
        acceptedButtons: Qt.LeftButton
        cursorShape: pressed ? Qt.ClosedHandCursor : Qt.ArrowCursor
        function windowPoint(mouse) { return mapToItem(null, mouse.x, mouse.y); }
        onPressed: function(mouse) {
            if (!(mouse.modifiers & Qt.ControlModifier)) { mouse.accepted = false; return; }
            var p = windowPoint(mouse);
            chatRoot.dragStarted(p.x, p.y);
        }
        onPositionChanged: function(mouse) {
            if (!pressed) return;
            var p = windowPoint(mouse);
            chatRoot.dragMoved(p.x, p.y);
        }
        onReleased: function(mouse) {
            var p = windowPoint(mouse);
            chatRoot.dragFinished(p.x, p.y);
        }
        onCanceled: chatRoot.dragFinished(-1, -1)
    }

    // Ctrl + wheel over any part of the chat. A MouseArea rather than a
    // WheelHandler: under Quickshell on Wayland the handler never receives wheel
    // events. It sits on top of everything but takes no buttons and no hover, and
    // a wheel without Ctrl is handed on, so scrolling and clicks work as before.
    // A notch is 120; touchpads send many small deltas, so they add up.
    MouseArea {
        anchors.fill: parent
        z: 100
        acceptedButtons: Qt.NoButton
        property real wheelRemainder: 0
        onWheel: function(wheel) {
            if (!(wheel.modifiers & Qt.ControlModifier)) { wheel.accepted = false; return; }
            wheelRemainder += wheel.angleDelta.y;
            const steps = Math.trunc(wheelRemainder / 120);
            wheelRemainder -= steps * 120;
            if (steps !== 0) AgentService.setBubbleFontSize(AgentService.bubbleFontSize + steps);
        }
    }

    Component.onCompleted: { loadMessages(); inputField.forceActiveFocus(); }

    Connections {
        target: AgentService

        function onVoiceTextReady(text, isFirstChunk) {
            if (!chatRoot.active) return;
            var currentText = inputField.text;
            var sep = "";
            if (currentText.length > 0) {
                sep = isFirstChunk ? "\n\n" : "\n";
            }
            inputField.text = currentText + sep + text;
            inputField.cursorPosition = inputField.text.length;
            inputField.forceActiveFocus();
        }

        function onMessageAdded(message) {
            if (message.role === "tool" || message.role === "tool_result") return;
            messageModel.append({ msgRole: message.role, msgContent: message.content, msgTimestamp: message.timestamp });
        }
    }
}
