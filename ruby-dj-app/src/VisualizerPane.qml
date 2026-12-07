import QtQuick

Item {
    id: root

    // Real spectrum from the daemon's shared cava monitor; 24 bands 0..1000.
    property var bands: []
    property int peak: 0
    property bool speaking: false
    property bool playing: false
    property bool active: true      // she's on air
    property bool available: true   // cava/levels feed live
    property int barCount: 24

    property bool sparkleOn: false
    property real energy: computeEnergy()
    property real mouthAmp: clamp(energy * 1.8, 0.0, 1.0) * (speaking ? 1.0 : clamp(energy * 1.4, 0.0, 1.0))

    function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)) }
    function bandValue(i) {
        if (!root.bands || i >= root.bands.length) return 0
        var raw = Number(root.bands[i]) || 0
        return clamp(raw / 1000.0, 0.0, 1.0)
    }
    function computeEnergy() {
        if (!root.bands || root.bands.length === 0) return 0
        var sum = 0, n = 0
        // weight the low-mids; voice + kick live there
        for (var i = 0; i < root.bands.length; i++) {
            sum += (Number(root.bands[i]) || 0)
            n++
        }
        return n > 0 ? clamp((sum / n) / 1000.0, 0.0, 1.0) : 0
    }
    function bandColor(v, i) {
        var t = Math.pow(clamp(v, 0, 1), 0.6)
        // ruby #e0115f -> gold #ffd166
        var r = 224 + (255 - 224) * t
        var g = 17  + (209 - 17)  * t
        var b = 95  + (102 - 95)  * t
        var dim = root.active ? 1.0 : 0.35
        return Qt.rgba(r/255 * dim, g/255 * dim, b/255 * dim, 1)
    }

    onPeakChanged: {
        if (root.peak > 900 && root.active) {
            sparkleOn = true
            sparkleTimer.restart()
        }
    }

    Timer { id: sparkleTimer; interval: 140; onTriggered: root.sparkleOn = false }

    readonly property real barZoneHeight: root.height
    readonly property real barWidth: (root.width - (root.barCount - 1) * 3) / root.barCount

    // ---------- spectrum ----------
    Row {
        anchors.fill: parent
        spacing: 3
        Repeater {
            model: root.barCount
            Rectangle {
                required property int index
                width: root.barWidth
                anchors.bottom: parent.bottom
                height: Math.max(3, root.barZoneHeight * 0.92 * Math.pow(root.bandValue(index), 0.75))
                radius: width / 2
                color: root.bandColor(root.bandValue(index), index)
                opacity: root.available ? 1.0 : 0.4
                Behavior on height { NumberAnimation { duration: 55; easing.type: Easing.OutCubic } }
                Behavior on color { ColorAnimation { duration: 80 } }

                // hot cap on bands past ~90%
                Rectangle {
                    anchors.top: parent.top
                    anchors.left: parent.left
                    anchors.right: parent.right
                    height: 3; radius: 1
                    color: root.sparkleOn ? "#ffd166" : "#e0115f"
                    opacity: root.bandValue(index) > 0.88 ? 1 : 0
                    Behavior on opacity { NumberAnimation { duration: 90 } }
                }
            }
        }
    }

    // ---------- Ruby in the centre ----------
    Item {
        id: faceZone
        anchors.centerIn: parent
        width: root.height * 0.62
        height: width

        // pulsing ring around her head, driven by energy + speaking
        Rectangle {
            anchors.centerIn: parent
            width: face.width + 18 + root.energy * 10
            height: width; radius: width / 2
            color: "transparent"
            border.width: 2
            border.color: root.speaking ? "#e0115f" : (root.sparkleOn ? "#ffd166" : "#4a2030")
            opacity: root.active ? 0.9 : 0.3
            Behavior on width { NumberAnimation { duration: 90 } }
            Behavior on border.color { ColorAnimation { duration: 120 } }
        }

        Rectangle {
            id: face
            anchors.centerIn: parent
            width: parent.width - 24
            height: width; radius: width / 2
            scale: 1.0 + root.energy * 0.06 + (root.sparkleOn ? 0.04 : 0.0)
            color: root.active ? "#1a1f25" : "#14171a"
            border.width: 2
            border.color: root.speaking ? "#e0115f" : "#e0115f88"
            Behavior on scale { NumberAnimation { duration: 70; easing.type: Easing.OutCubic } }

            // Ruby herself, centred.
            Image {
                id: rubyFaceImg
                anchors.fill: parent
                anchors.margins: 3
                source: "qrc:/assets/ruby-dj-face.png"
                fillMode: Image.PreserveAspectCrop
                smooth: true
                mipmap: true
                opacity: root.active ? 1.0 : 0.4
                Behavior on opacity { NumberAnimation { duration: 200 } }
            }
            // speaking highlight sweep
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 4 + root.mouthAmp * 10
                color: root.speaking ? "#e0115f" : "#ffd166"
                opacity: root.mouthAmp * 0.55
                Behavior on height { NumberAnimation { duration: 45 } }
            }
        }

        // beat sparkles
        Repeater {
            model: 6
            Rectangle {
                property real ang: index * (Math.PI * 2 / 6)
                property real reach: face.width * 0.62 + (root.sparkleOn ? 10 : 0)
                x: face.width / 2 + 12 + Math.cos(ang) * reach - width / 2
                y: face.height / 2 + 12 + Math.sin(ang) * reach - height / 2
                width: root.sparkleOn ? 5 : 3; height: width; radius: width / 2
                color: index % 2 ? "#ffd166" : "#e0115f"
                opacity: root.sparkleOn ? 1 : 0
                scale: root.sparkleOn ? 1 : 0.3
                Behavior on opacity { NumberAnimation { duration: 120 } }
                Behavior on scale { NumberAnimation { duration: 120; easing.type: Easing.OutBack } }
                Behavior on x { NumberAnimation { duration: 120 } }
                Behavior on y { NumberAnimation { duration: 120 } }
            }
        }
    }

    // subtle inactive veil
    Rectangle {
        anchors.fill: parent; radius: 8
        color: "#000000"
        opacity: root.active ? 0 : 0.25
        Behavior on opacity { NumberAnimation { duration: 200 } }
    }
}
