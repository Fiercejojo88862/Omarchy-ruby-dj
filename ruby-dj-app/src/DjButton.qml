import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material

Button {
    id: root
    property color accent: "#e0115f"
    property color sparkle: "#ffd166"

    scale: !enabled ? 1.0 : (pressed ? 0.94 : (hovered ? 1.05 : 1.0))
    Behavior on scale { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }

    contentItem: Label {
        text: root.text
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        color: root.enabled ? "#f4f0f4" : "#6b7480"
        font.family: root.font.family
        font.pixelSize: root.font.pixelSize
        font.bold: true
    }

    background: Rectangle {
        radius: 8
        color: root.enabled
               ? (root.pressed ? Qt.darker(root.accent, 1.25)
                  : root.hovered ? Qt.lighter(root.accent, 1.15) : root.accent)
               : "#22252b"
        border.width: root.hovered && root.enabled ? 1 : 0
        border.color: root.sparkle

        Behavior on color { ColorAnimation { duration: 110 } }

        // Tiny sparkle that twinkles on hover/press.
        Rectangle {
            anchors.top: parent.top
            anchors.right: parent.right
            anchors.margins: 4
            width: 4; height: 4; radius: 2
            color: root.sparkle
            opacity: (root.hovered || root.pressed) && root.enabled ? 1 : 0
            scale: (root.hovered || root.pressed) ? 1.3 : 0.4
            Behavior on opacity { NumberAnimation { duration: 120 } }
            Behavior on scale { NumberAnimation { duration: 120; easing.type: Easing.OutBack } }
        }
    }
}
