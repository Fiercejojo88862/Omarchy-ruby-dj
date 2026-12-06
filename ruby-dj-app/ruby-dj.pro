QT += core gui qml quick quickcontrols2 network dbus
CONFIG += c++17 release
TARGET = ruby-dj
TEMPLATE = app

HEADERS += src/backend.h
SOURCES += src/main.cpp src/backend.cpp
RESOURCES += src/resources.qrc
