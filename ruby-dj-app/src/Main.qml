import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

ApplicationWindow {
    id: root
    width: 380
    height: 560
    visible: true
    title: qsTr("Ruby DJ")
    color: "#101418"
    Material.theme: Material.Dark
    Material.accent: "#e0115f"

    ScrollView {
        id: scrollView
        anchors.fill: parent
        clip: true
        padding: 16
        rightPadding: 16 + effectiveScrollBarWidth
        contentWidth: availableWidth
        contentHeight: controls.implicitHeight
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        ScrollBar.vertical.policy: ScrollBar.AsNeeded

        ColumnLayout {
            id: controls
            width: scrollView.availableWidth
            spacing: 12

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                // spinning record + pulse + VU
                Item { width: 34; height: 34
                    Rectangle { id: rec; anchors.fill: parent; radius: width/2; color: "#1a1f25"; border.color: "#e0115f"; border.width: 2
                        Rectangle { anchors.centerIn: parent; width: 10; height: 10; radius: 5; color: "#e0115f" }
                        Rectangle { anchors.centerIn: parent; width: 22; height: 22; radius: 11; color: "transparent"; border.color: "#3a2a32"; border.width: 1 }
                        NumberAnimation { target: rec; property: "rotation"; from: 0; to: 360; duration: 3200; loops: Animation.Infinite; running: backend.enabled && backend.playing }
                    }
                }
                ColumnLayout { spacing: 0
                    Label { text: "Ruby DJ"; font.pixelSize: 22; font.bold: true; color: "#e0115f" }
                    Label { text: backend.enabled && backend.playing ? qsTr("ON AIR • LET'S MIX") : (backend.enabled ? qsTr("armed & ready") : qsTr("standing by")); color: "#ffd166"; font.pixelSize: 10; font.bold: true }
                }
                Item { Layout.fillWidth: true }
                Switch {
                    id: master
                    checked: backend.enabled
                    onToggled: backend.setEnabled(checked)
                    ToolTip.text: qsTr("Switch Ruby DJ on/off (her sign-off easter egg plays when turning off)")
                    ToolTip.visible: hovered
                }
            }

            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                color: "#9aa3ad"
                text: backend.online ? (backend.playing ? qsTr("On air") : qsTr("Paused"))
                                     : qsTr("Daemon offline — is dj-cara.service running?")
            }

            // Status badges
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                Label { text: backend.bridgeSource === "" ? qsTr("Disconnected") : (backend.bridgeSource.toLowerCase().indexOf("musickit") >= 0 ? qsTr("MusicKit") : (backend.bridgeSource.toLowerCase().indexOf("dom") >= 0 ? qsTr("DOM") : backend.bridgeSource)); color: "#9aa3ad"; font.pixelSize: 11 }
                Label { text: backend.brainMode === "ollama" ? qsTr("Ollama Live") : qsTr("Fallback Pool"); color: "#9aa3ad"; font.pixelSize: 11 }
                Label { text: backend.networkConnected ? qsTr("Wi-Fi/Net") : qsTr("Offline"); color: "#9aa3ad"; font.pixelSize: 11 }
                Item { Layout.fillWidth: true }
            }

            VisualizerPane {
                Layout.fillWidth: true
                Layout.preferredHeight: 170
                bands: backend.bands
                peak: backend.peak
                speaking: backend.speaking
                playing: backend.playing
                active: backend.enabled
                available: backend.levelsAvailable && backend.online
            }

            // Now playing
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: nowCol.implicitHeight + 16
                radius: 8
                color: "#1a1f25"; border.color: backend.enabled ? "#e0115f" : "transparent"; border.width: backend.enabled ? 1 : 0
                ColumnLayout {
                    id: nowCol
                    anchors.fill: parent
                    anchors.margins: 8
                    spacing: 2
                    Label { text: backend.title || qsTr("Nothing playing"); font.bold: true; elide: Text.ElideRight; Layout.fillWidth: true }
                    Label { text: backend.artist; color: "#9aa3ad"; elide: Text.ElideRight; Layout.fillWidth: true }
                    Label {
                        text: backend.nextTitle ? qsTr("Next: %1 — %2").arg(backend.nextTitle).arg(backend.nextArtist)
                                                : qsTr("Next: unknown")
                        color: "#6b7480"; elide: Text.ElideRight; Layout.fillWidth: true
                    }
                }
            }

            // Identity
            RowLayout {
                Layout.fillWidth: true
                Label { text: qsTr("Your name"); color: "#9aa3ad"; Layout.preferredWidth: 90 }
                TextField { Layout.fillWidth: true; text: backend.userName; onEditingFinished: backend.setUserName(text); enabled: backend.online; placeholderText: qsTr("User") }
            }
            RowLayout {
                Layout.fillWidth: true
                Label { text: qsTr("Station name"); color: "#9aa3ad"; Layout.preferredWidth: 90 }
                TextField { Layout.fillWidth: true; text: backend.stationName; onEditingFinished: backend.setStationName(text); enabled: backend.online; placeholderText: qsTr("My Omarchy System") }
            }

            // Output + transition (real dropdowns from the daemon)
            RowLayout {
                Layout.fillWidth: true
                Label { text: qsTr("Output sink"); color: "#9aa3ad"; Layout.preferredWidth: 90 }
                ComboBox {
                    Layout.fillWidth: true; model: backend.sinks
                    currentIndex: backend.sinks.indexOf(backend.outputSink)
                    onActivated: (i) => backend.setOutputSink(model[i].split(" — ")[0])
                    enabled: backend.online
                    Component.onCompleted: backend.refreshSinks()
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Label { text: qsTr("Transition preset"); color: "#9aa3ad"; Layout.preferredWidth: 90 }
                ComboBox {
                    Layout.fillWidth: true; model: backend.effectsPresets
                    currentIndex: backend.effectsPresets.indexOf(backend.effectsPreset)
                    onActivated: (i) => backend.setEffectsPreset(model[i])
                    enabled: backend.online
                }
            }

            // Mix two songs of choice (needs readable audio files; DRM streams can't be mixed)
            ColumnLayout {
                Layout.fillWidth: true; spacing: 4
                RowLayout { Layout.fillWidth: true
                    Label { text: qsTr("Mix A"); color: "#9aa3ad"; Layout.preferredWidth: 60 }
                    TextField { Layout.fillWidth: true; placeholderText: qsTr("song name"); onEditingFinished: backend.setMixSongA(text) }
                    TextField { Layout.fillWidth: true; placeholderText: qsTr("audio file"); onEditingFinished: backend.setMixFileA(text) }
                }
                RowLayout { Layout.fillWidth: true
                    Label { text: qsTr("Mix B"); color: "#9aa3ad"; Layout.preferredWidth: 60 }
                    TextField { Layout.fillWidth: true; placeholderText: qsTr("song name"); onEditingFinished: backend.setMixSongB(text) }
                    TextField { Layout.fillWidth: true; placeholderText: qsTr("audio file"); onEditingFinished: backend.setMixFileB(text) }
                }
                DjButton { Layout.fillWidth: true; text: qsTr("Mix These Two Songs"); accent: "#0ea5a4"; enabled: backend.online; onClicked: backend.mixTwo() }
            }

            // Ruby runs DJ effects + tempo herself; no per-effect buttons.
            ColumnLayout {
                Layout.fillWidth: true; spacing: 6
                Switch {
                    Layout.fillWidth: true
                    text: qsTr("Ruby auto effects: scratches, rewinds, claps, drops, horn")
                    checked: backend.autoFx
                    onToggled: backend.setAutoFx(checked)
                    enabled: backend.online
                }
                Switch {
                    Layout.fillWidth: true
                    text: qsTr("Ruby matches BPM / tempo to next track when known")
                    checked: backend.autoTempoMatch
                    onToggled: backend.setAutoTempoMatch(checked)
                    enabled: backend.online
                }
                Label {
                    Layout.fillWidth: true; wrapMode: Text.WordWrap
                    color: "#6b7480"; font.pixelSize: 10
                    text: qsTr("She picks scratches, rewinds, needle drops, scratch bursts, claps, beat drops, airhorn accents, and safe BPM rate matching. She only changes BPM when current + next BPM are known.")
                }
            }

            // Live DJ action bar
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                DjButton { text: qsTr("Speak Now"); Layout.fillWidth: true; enabled: backend.online; onClicked: backend.speakNow() }
                DjButton { text: qsTr("Roast Track"); Layout.fillWidth: true; accent: "#ffd166"; sparkle: "#e0115f"; enabled: backend.online; onClicked: backend.roastTrack() }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                DjButton { text: qsTr("Test Voice & Duck"); Layout.fillWidth: true; accent: "#c4b5fd"; enabled: backend.online; onClicked: backend.testVoice() }
                DjButton { text: qsTr("Panic Un-Duck"); Layout.fillWidth: true; accent: "#b91c1c"; sparkle: "#ffd166"; enabled: backend.online; onClicked: backend.panicUnDuck() }
            }

            // Last spoken line
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: lastCol.implicitHeight + 12
                radius: 8; color: "#1a1f25"
                ColumnLayout { id: lastCol; anchors.fill: parent; anchors.margins: 6
                    Label { text: backend.lastTrigger !== "" ? qsTr("Last spoken [%1]").arg(backend.lastTrigger) : qsTr("Last spoken"); color: "#6b7480"; font.pixelSize: 11 }
                    Label { text: backend.lastLine || qsTr("Nothing said yet."); wrapMode: Text.WordWrap; Layout.fillWidth: true; color: "#cdd3da" }
                }
            }

            // Feature toggles
            Switch { text: qsTr("Automix (blend end of song) 🎧"); checked: backend.automix; onToggled: backend.setAutomix(checked); enabled: backend.online }
            Switch { text: qsTr("Taste judgments"); checked: backend.taste; onToggled: backend.setTaste(checked); enabled: backend.online }
            Switch { text: qsTr("Desktop notifications"); checked: backend.notifications; onToggled: backend.setNotifications(checked); enabled: backend.online }

            RowLayout {
                Layout.fillWidth: true
                Label { text: qsTr("Announce every N tracks"); color: "#9aa3ad"; Layout.fillWidth: true }
                SpinBox {
                    from: 1; to: 99
                    value: backend.announceEvery
                    onValueModified: backend.setAnnounceEvery(value)
                    enabled: backend.online
                }
            }

            // Announcement timing
            RowLayout {
                Layout.fillWidth: true
                Label { text: qsTr("Outro trigger (s)"); color: "#9aa3ad"; Layout.fillWidth: true }
                SpinBox { from: 0; to: 60; value: Math.round(backend.outroSeconds); onValueModified: backend.setOutroSeconds(value); enabled: backend.online }
            }
            RowLayout {
                Layout.fillWidth: true
                Label { text: qsTr("Taste cooldown (s)"); color: "#9aa3ad"; Layout.fillWidth: true }
                SpinBox { from: 0; to: 3600; stepSize: 5; value: Math.round(backend.tasteCooldown); onValueModified: backend.setTasteCooldown(value); enabled: backend.online }
            }

            // Automix tuning
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 4
                visible: backend.automix
                Label { text: qsTr("Mix tail: %1 s").arg(backend.automixTail.toFixed(1)); color: "#9aa3ad" }
                Slider { from: 1; to: 30; stepSize: 0.5; value: backend.automixTail; onMoved: backend.setAutomixTail(value); Layout.fillWidth: true }
                Label { text: qsTr("Mix overlap: %1 s").arg(backend.automixOverlap.toFixed(1)); color: "#9aa3ad" }
                Slider { from: 0.5; to: 30; stepSize: 0.5; value: backend.automixOverlap; onMoved: backend.setAutomixOverlap(value); Layout.fillWidth: true }
                Label { text: qsTr("Mix level: %1 %").arg(backend.automixLevel); color: "#9aa3ad" }
                Slider { from: 0; to: 100; value: backend.automixLevel; onMoved: backend.setAutomixLevel(value); Layout.fillWidth: true }
                Label { text: qsTr("Mix filter: %1 Hz").arg(backend.automixLowpass); color: "#9aa3ad" }
                Slider { from: 200; to: 20000; stepSize: 100; value: backend.automixLowpass; onMoved: backend.setAutomixLowpass(value); Layout.fillWidth: true }
            }

            RowLayout {
                Layout.fillWidth: true
                Label { text: qsTr("Duck level: %1 %").arg(backend.duckPercent); color: "#9aa3ad"; Layout.fillWidth: true }
                Slider { from: 0; to: 100; value: backend.duckPercent; onMoved: backend.setDuckPercent(value); Layout.fillWidth: true }
            }

            // Tone dials
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 4
                Label { text: qsTr("Vulgarity: %1").arg(backend.vulgarity); color: "#9aa3ad" }
                Slider { from: 0; to: 100; value: backend.vulgarity; onMoved: backend.setVulgarity(value); enabled: backend.online; Layout.fillWidth: true }
                Label { text: qsTr("Lightness: %1").arg(backend.lightness); color: "#9aa3ad" }
                Slider { from: 0; to: 100; value: backend.lightness; onMoved: backend.setLightness(value); enabled: backend.online; Layout.fillWidth: true }
            }

            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                color: "#6b7480"; font.pixelSize: 10
                text: qsTr("AI works offline with a locally pulled model; only external BPM/trivia/weather need Wi-Fi/Ethernet; nothing is downloaded automatically.")
            }

            DjButton {
                Layout.fillWidth: true
                text: qsTr("Switch off (easter egg)")
                accent: "#7c2d12"; sparkle: "#ffd166"
                enabled: backend.online && backend.enabled
                onClicked: backend.setEnabled(false)
            }
        }
    }

    // disclaimer shown in-app and at install time
    // (see DISCLAIMER in project root)

    Shortcut { sequence: "Q"; onActivated: Qt.quit() }
    Shortcut { sequence: "Space"; onActivated: backend.setEnabled(!backend.enabled) }
}
