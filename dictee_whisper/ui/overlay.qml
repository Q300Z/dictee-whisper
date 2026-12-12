import QtQuick
import QtQuick.Effects
import QtQuick.Layouts
import QtQuick.Window
import org.kde.layershell 1.0 as LayerShell

// Barre flottante d'enregistrement / transcription (fidèle aux maquettes
// .stitch/designs/overlay-*.html et au design system Breeze de DESIGN.md).
// Fenêtre d'application : sans bordure, toujours au-dessus, sans voler le
// focus (« never an OS-style OSD », DESIGN.md §1).
Window {
    id: root

    property string mode: "idle" // "idle" | "recording" | "transcribing"
    property string modelName: "whisper-small"
    property string timerText: "00:00"
    property var levels: [] // niveaux RMS réels [0, 1] — Recorder.WAVEFORM_BARS éléments
    // Palette : injectée par overlay.py depuis kdeglobals (thème système live).
    // Les défauts ci-dessous sont les valeurs Breeze Light des maquettes.
    property color surfaceColor: "#eff0f1"
    property color textColor: "#232629"
    property color accentColor: "#3daee9"
    property color negativeColor: "#da4453"
    property color chipColor: "#e3e5e6"
    property color borderColor: "#dee0e2"
    property color borderStrongColor: "#d3d6d9"
    property color accentHoverColor: "#4eb8ee"
    property color chipHoverColor: "#d8dadc"
    signal stopRequested()
    signal cancelRequested()

    readonly property int barWidth: 640
    readonly property int barHeight: 64

    width: root.barWidth
    height: root.barHeight + 10 + hintWrap.implicitHeight + 6
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
    visible: false

    // Layer-shell (Wayland) : placement déterministe en haut de l'écran, sans
    // interactivité clavier (ne vole jamais le focus). Ces propriétés sont
    // ignorées sous X11, où le positionnement setX/setY prend le relais.
    LayerShell.Window.anchors: LayerShell.Window.AnchorTop
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityNone
    LayerShell.Window.exclusionZone: 0
    LayerShell.Window.margins.top: 80
    // Multi-écrans : la barre suit l'écran actif (celui de la fenêtre au focus).
    LayerShell.Window.wantsToBeOnActiveScreen: true

    Column {
        id: anchor
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        spacing: 10

        // ---- Panneau flottant (Breeze) : barre + ombre douce ----
        Item {
            id: barWrap
            width: root.barWidth
            height: root.barHeight

            Rectangle {
                id: bar
                anchors.fill: parent
                radius: 8
                color: Qt.rgba(root.surfaceColor.r, root.surfaceColor.g, root.surfaceColor.b, 0.96)
                border.color: root.borderColor
                border.width: 1
            }

            MultiEffect {
                source: bar
                anchors.fill: bar
                shadowEnabled: true
                shadowBlur: 0.6
                shadowColor: "#38141618"
                shadowVerticalOffset: 6
            }

            // ---- État enregistrement ----
            Item {
                id: recLayer
                visible: root.mode === "recording"
                anchors.fill: parent

                // Point rouge pulsé + libellé (gauche).
                Item {
                    id: recStatus
                    width: recStatusRow.implicitWidth
                    height: recStatusRow.implicitHeight
                    anchors.left: recLayer.left
                    anchors.leftMargin: 20
                    anchors.verticalCenter: parent.verticalCenter

                    RowLayout {
                        id: recStatusRow
                        spacing: 10

                        Item {
                            Layout.preferredWidth: 12
                            Layout.preferredHeight: 12
                            Layout.alignment: Qt.AlignVCenter

                            Rectangle {
                                id: pulse
                                anchors.centerIn: parent
                                width: 12
                                height: 12
                                radius: 6
                                color: Qt.rgba(root.negativeColor.r, root.negativeColor.g, root.negativeColor.b, 0.35)
                                SequentialAnimation on scale {
                                    running: root.mode === "recording"
                                    loops: Animation.Infinite
                                    NumberAnimation { from: 0.7; to: 1.75; duration: 1100; easing.type: Easing.OutQuad }
                                }
                                ParallelAnimation {
                                    running: root.mode === "recording"
                                    loops: Animation.Infinite
                                    NumberAnimation { target: pulse; property: "opacity"; from: 0.8; to: 0.0; duration: 1100 }
                                }
                            }

                            Rectangle {
                                anchors.centerIn: parent
                                width: 8
                                height: 8
                                radius: 4
                                color: root.negativeColor
                            }
                        }

                        Text {
                            Layout.alignment: Qt.AlignVCenter
                            text: "Enregistrement"
                            font.family: "Noto Sans"
                            font.pixelSize: 14
                            font.weight: Font.Medium
                            color: root.textColor
                        }
                    }
                }

                Rectangle {
                    id: sep1
                    width: 1
                    height: 28
                    color: root.borderColor
                    anchors.left: recStatus.right
                    anchors.leftMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                }

                // Forme d'onde (centre, entre les deux séparateurs) : hauteurs
                // pilotées par les niveaux RMS réels du démon ( Recorder.levels(),
                // 24 barres, dernière à droite). L'animation adoucit chaque mise
                // à jour (~15 Hz) pour un rendu fluide qui suit la voix.
                Item {
                    id: waveform
                    anchors.left: sep1.right
                    anchors.leftMargin: 14
                    anchors.right: sep2.left
                    anchors.rightMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                    height: 32

                    Row {
                        anchors.centerIn: parent
                        spacing: 3.5
                        Repeater {
                            model: 24 // = Recorder.WAVEFORM_BARS
                            delegate: Item {
                                width: 3
                                height: 32
                                Rectangle {
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: 3
                                    radius: 1.5
                                    color: root.accentColor
                                    height: Math.max(4, (index < root.levels.length ? root.levels[index] : 0) * 30)
                                    Behavior on height {
                                        NumberAnimation { duration: 100; easing.type: Easing.OutQuad }
                                    }
                                }
                            }
                        }
                    }
                }

                Rectangle {
                    id: sep2
                    width: 1
                    height: 28
                    color: root.borderColor
                    anchors.right: metaRec.left
                    anchors.rightMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                }

                // Puce modèle + chrono + bouton stop (droite).
                Item {
                    id: metaRec
                    width: metaRecRow.implicitWidth
                    height: metaRecRow.implicitHeight
                    anchors.right: recLayer.right
                    anchors.rightMargin: 16
                    anchors.verticalCenter: parent.verticalCenter

                    RowLayout {
                        id: metaRecRow
                        spacing: 12

                        Rectangle {
                            Layout.alignment: Qt.AlignVCenter
                            radius: 4
                            color: root.chipColor
                            border.color: root.borderStrongColor
                            border.width: 1
                            implicitWidth: chipText.implicitWidth + 16
                            implicitHeight: chipText.implicitHeight + 8

                            Text {
                                id: chipText
                                anchors.centerIn: parent
                                text: root.modelName
                                font.family: "JetBrains Mono, monospace"
                                font.pixelSize: 12
                                color: root.textColor
                            }
                        }

                        Text {
                            Layout.alignment: Qt.AlignVCenter
                            text: root.timerText
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: 14
                            font.weight: Font.Medium
                            color: root.textColor
                        }

                        MouseArea {
                            id: stopArea
                            Layout.alignment: Qt.AlignVCenter
                            Layout.preferredWidth: 36
                            Layout.preferredHeight: 36
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.stopRequested()

                            Rectangle {
                                anchors.fill: parent
                                radius: 18
                                color: stopArea.containsMouse ? root.accentHoverColor : root.accentColor
                                scale: stopArea.pressed ? 0.94 : 1.0
                                Behavior on scale { NumberAnimation { duration: 80 } }

                                Rectangle {
                                    anchors.centerIn: parent
                                    width: 12
                                    height: 12
                                    radius: 2
                                    color: "#FFFFFF"
                                }
                            }
                        }

                        MouseArea {
                            id: cancelRecMouse
                            Layout.alignment: Qt.AlignVCenter
                            Layout.preferredWidth: 36
                            Layout.preferredHeight: 36
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.cancelRequested()

                            Rectangle {
                                anchors.fill: parent
                                radius: 18
                                color: cancelRecMouse.containsMouse ? root.chipHoverColor : root.chipColor
                                border.color: root.borderStrongColor
                                border.width: 1

                                Item {
                                    anchors.centerIn: parent
                                    width: 10
                                    height: 10
                                    Rectangle {
                                        anchors.centerIn: parent
                                        width: 10
                                        height: 1.6
                                        radius: 0.8
                                        color: root.textColor
                                        rotation: 45
                                    }
                                    Rectangle {
                                        anchors.centerIn: parent
                                        width: 10
                                        height: 1.6
                                        radius: 0.8
                                        color: root.textColor
                                        rotation: -45
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // ---- État transcription ----
            Item {
                id: transLayer
                visible: root.mode === "transcribing"
                anchors.fill: parent

                Item {
                    id: transStatus
                    width: transStatusRow.implicitWidth
                    height: transStatusRow.implicitHeight
                    anchors.left: transLayer.left
                    anchors.leftMargin: 20
                    anchors.verticalCenter: parent.verticalCenter

                    RowLayout {
                        id: transStatusRow
                        spacing: 10

                        Item {
                            Layout.preferredWidth: 16
                            Layout.preferredHeight: 16
                            Layout.alignment: Qt.AlignVCenter

                            Canvas {
                                id: spinnerCanvas
                                // Copie locale de l'accent : permet de repaint
                                // le canvas quand le thème système change.
                                property color accent: root.accentColor
                                onAccentChanged: requestPaint()
                                anchors.fill: parent
                                onPaint: {
                                    var ctx = getContext("2d")
                                    ctx.reset()
                                    ctx.lineWidth = 2
                                    ctx.strokeStyle = Qt.rgba(accent.r, accent.g, accent.b, 0.25)
                                    ctx.beginPath()
                                    ctx.arc(8, 8, 6, 0, 2 * Math.PI)
                                    ctx.stroke()
                                    ctx.strokeStyle = accent
                                    ctx.lineCap = "round"
                                    ctx.beginPath()
                                    ctx.arc(8, 8, 6, -Math.PI / 2, 0)
                                    ctx.stroke()
                                }
                            }

                            RotationAnimation on rotation {
                                running: root.mode === "transcribing"
                                loops: Animation.Infinite
                                from: 0
                                to: 360
                                duration: 900
                            }
                        }

                        Text {
                            Layout.alignment: Qt.AlignVCenter
                            text: "Transcription en cours…"
                            font.family: "Noto Sans"
                            font.pixelSize: 14
                            font.weight: Font.Medium
                            color: root.textColor
                        }
                    }
                }

                Rectangle {
                    id: sepT
                    width: 1
                    height: 28
                    color: root.borderColor
                    anchors.left: transStatus.right
                    anchors.leftMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                }

                Item {
                    id: metaTrans
                    width: metaTransRow.implicitWidth
                    height: metaTransRow.implicitHeight
                    anchors.right: transLayer.right
                    anchors.rightMargin: 16
                    anchors.verticalCenter: parent.verticalCenter

                    RowLayout {
                        id: metaTransRow
                        spacing: 12

                        Rectangle {
                            Layout.alignment: Qt.AlignVCenter
                            radius: 4
                            color: root.chipColor
                            border.color: root.borderStrongColor
                            border.width: 1
                            implicitWidth: chipTextT.implicitWidth + 16
                            implicitHeight: chipTextT.implicitHeight + 8

                            Text {
                                id: chipTextT
                                anchors.centerIn: parent
                                text: root.modelName
                                font.family: "JetBrains Mono, monospace"
                                font.pixelSize: 12
                                color: root.textColor
                            }
                        }

                        Text {
                            Layout.alignment: Qt.AlignVCenter
                            text: root.timerText
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: 14
                            font.weight: Font.Medium
                            color: root.textColor
                        }

                        MouseArea {
                            id: cancelMouse
                            Layout.alignment: Qt.AlignVCenter
                            Layout.preferredWidth: 36
                            Layout.preferredHeight: 36
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.cancelRequested()

                            Rectangle {
                                id: cancelArea
                                anchors.fill: parent
                                radius: 18
                                color: cancelMouse.containsMouse ? root.chipHoverColor : root.chipColor
                                border.color: root.borderStrongColor
                                border.width: 1

                                Item {
                                    anchors.centerIn: parent
                                    width: 10
                                    height: 10
                                    Rectangle {
                                        anchors.centerIn: parent
                                        width: 10
                                        height: 1.6
                                        radius: 0.8
                                        color: root.textColor
                                        rotation: 45
                                    }
                                    Rectangle {
                                        anchors.centerIn: parent
                                        width: 10
                                        height: 1.6
                                        radius: 0.8
                                        color: root.textColor
                                        rotation: -45
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        // ---- Légende sous la barre ----
        Item {
            id: hintWrap
            implicitWidth: hint.implicitWidth
            implicitHeight: hint.implicitHeight

            Text {
                id: hint
                text: root.mode === "recording" ? "■ arrêter · × annuler" : "× pour annuler"
                font.family: "Noto Sans"
                font.pixelSize: 12
                // Texte système (blanc en thème sombre, sombre en thème clair) ;
                // l'ombre prend la couleur opposée pour rester lisible partout.
                color: root.textColor
            }

            MultiEffect {
                source: hint
                anchors.fill: hint
                shadowEnabled: true
                shadowBlur: 0.3
                shadowColor: Qt.rgba(1 - root.textColor.r, 1 - root.textColor.g, 1 - root.textColor.b, 0.55)
                shadowVerticalOffset: 1
            }
        }
    }
}