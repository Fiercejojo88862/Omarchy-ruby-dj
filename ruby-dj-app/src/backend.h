#pragma once

#include <QObject>
#include <QJsonObject>
#include <QJsonArray>
#include <QString>
#include <QTimer>

class QNetworkAccessManager;
class QNetworkReply;

// Ruby DJ daemon bridge: polls the loopback status endpoint and posts control
// changes. No user data leaves the machine.
class Backend : public QObject
{
    Q_OBJECT
    Q_PROPERTY(bool online READ online NOTIFY stateChanged)
    Q_PROPERTY(bool enabled READ enabled NOTIFY stateChanged)
    Q_PROPERTY(bool automix READ automix NOTIFY stateChanged)
    Q_PROPERTY(bool autoFx READ autoFx NOTIFY stateChanged)
    Q_PROPERTY(bool autoTempoMatch READ autoTempoMatch NOTIFY stateChanged)
    Q_PROPERTY(bool taste READ taste NOTIFY stateChanged)
    Q_PROPERTY(bool notifications READ notifications NOTIFY stateChanged)
    Q_PROPERTY(bool suggestionMode READ suggestionMode NOTIFY stateChanged)
    Q_PROPERTY(int announceEvery READ announceEvery NOTIFY stateChanged)
    Q_PROPERTY(int vulgarity READ vulgarity NOTIFY stateChanged)
    Q_PROPERTY(int lightness READ lightness NOTIFY stateChanged)
    Q_PROPERTY(int roastIntensity READ roastIntensity NOTIFY stateChanged)
    Q_PROPERTY(QString affection READ affection NOTIFY stateChanged)
    Q_PROPERTY(double outroSeconds READ outroSeconds NOTIFY stateChanged)
    Q_PROPERTY(double tasteCooldown READ tasteCooldown NOTIFY stateChanged)
    Q_PROPERTY(double automixTail READ automixTail NOTIFY stateChanged)
    Q_PROPERTY(double automixOverlap READ automixOverlap NOTIFY stateChanged)
    Q_PROPERTY(int automixLevel READ automixLevel NOTIFY stateChanged)
    Q_PROPERTY(int automixLowpass READ automixLowpass NOTIFY stateChanged)
    Q_PROPERTY(bool automixSilenceTrim READ automixSilenceTrim NOTIFY stateChanged)
    Q_PROPERTY(int duckPercent READ duckPercent NOTIFY stateChanged)
    Q_PROPERTY(QString lastLine READ lastLine NOTIFY stateChanged)
    Q_PROPERTY(QString userName READ userName NOTIFY stateChanged)
    Q_PROPERTY(QString stationName READ stationName NOTIFY stateChanged)
    Q_PROPERTY(QString mixSongA READ mixSongA NOTIFY stateChanged)
    Q_PROPERTY(QString mixSongB READ mixSongB NOTIFY stateChanged)
    Q_PROPERTY(QString mixFileA READ mixFileA NOTIFY stateChanged)
    Q_PROPERTY(QString mixFileB READ mixFileB NOTIFY stateChanged)
    Q_PROPERTY(QStringList sinks READ sinks NOTIFY stateChanged)
    Q_PROPERTY(QStringList effectsPresets READ effectsPresets NOTIFY stateChanged)
    Q_PROPERTY(QString outputSink READ outputSink NOTIFY stateChanged)
    Q_PROPERTY(QString effectsPreset READ effectsPreset NOTIFY stateChanged)
    Q_PROPERTY(QString lastTrigger READ lastTrigger NOTIFY stateChanged)
    Q_PROPERTY(QString bridgeSource READ bridgeSource NOTIFY stateChanged)
    Q_PROPERTY(QString brainMode READ brainMode NOTIFY stateChanged)
    Q_PROPERTY(QVariantList onToday READ onToday NOTIFY onTodayChanged)
    Q_PROPERTY(QString onTodayStatus READ onTodayStatus NOTIFY onTodayChanged)
    Q_PROPERTY(QString exportStatus READ exportStatus NOTIFY onTodayChanged)
    Q_PROPERTY(QString bridgeSourceBadge READ bridgeSource NOTIFY stateChanged)
    Q_PROPERTY(bool networkConnected READ networkConnected NOTIFY stateChanged)
    Q_PROPERTY(QString title READ title NOTIFY stateChanged)
    Q_PROPERTY(QString artist READ artist NOTIFY stateChanged)
    Q_PROPERTY(QString nextTitle READ nextTitle NOTIFY stateChanged)
    Q_PROPERTY(QString nextArtist READ nextArtist NOTIFY stateChanged)
    Q_PROPERTY(bool playing READ playing NOTIFY stateChanged)
    Q_PROPERTY(QVariantList bands READ bands NOTIFY levelsChanged)
    Q_PROPERTY(int peak READ peak NOTIFY levelsChanged)
    Q_PROPERTY(bool speaking READ speaking NOTIFY levelsChanged)
    Q_PROPERTY(bool levelsAvailable READ levelsAvailable NOTIFY levelsChanged)

public:
    explicit Backend(QObject *parent = nullptr);

    bool online() const { return m_online; }
    bool enabled() const { return m_enabled; }
    bool automix() const { return m_automix; }
    bool autoFx() const { return m_autoFx; }
    bool autoTempoMatch() const { return m_autoTempoMatch; }
    bool taste() const { return m_taste; }
    bool notifications() const { return m_notifications; }
    bool suggestionMode() const { return m_suggestionMode; }
    int announceEvery() const { return m_announceEvery; }
    int vulgarity() const { return m_vulgarity; }
    int lightness() const { return m_lightness; }
    int roastIntensity() const { return m_roastIntensity; }
    QString affection() const { return m_affection; }
    double outroSeconds() const { return m_outroSeconds; }
    double tasteCooldown() const { return m_tasteCooldown; }
    double automixTail() const { return m_automixTail; }
    double automixOverlap() const { return m_automixOverlap; }
    int automixLevel() const { return m_automixLevel; }
    int automixLowpass() const { return m_automixLowpass; }
    bool automixSilenceTrim() const { return m_automixSilenceTrim; }
    int duckPercent() const { return m_duckPercent; }
    QString lastLine() const { return m_lastLine; }
    QString userName() const { return m_userName; }
    QString stationName() const { return m_stationName; }
    QString mixSongA() const { return m_mixSongA; }
    QString mixSongB() const { return m_mixSongB; }
    QString mixFileA() const { return m_mixFileA; }
    QString mixFileB() const { return m_mixFileB; }
    QStringList sinks() const { return m_sinks; }
    QStringList effectsPresets() const { return m_effectsPresets; }
    QString outputSink() const { return m_outputSink; }
    QString effectsPreset() const { return m_effectsPreset; }
    QString lastTrigger() const { return m_lastTrigger; }
    QString bridgeSource() const { return m_bridgeSource; }
    QString brainMode() const { return m_brainMode; }
    QVariantList onToday() const { return m_onToday; }
    QString onTodayStatus() const { return m_onTodayStatus; }
    QString exportStatus() const { return m_exportStatus; }
    bool networkConnected() const { return m_networkConnected; }
    QString title() const { return m_title; }
    QString artist() const { return m_artist; }
    QString nextTitle() const { return m_nextTitle; }
    QString nextArtist() const { return m_nextArtist; }
    bool playing() const { return m_playing; }
    QVariantList bands() const { return m_bands; }
    int peak() const { return m_peak; }
    bool speaking() const { return m_speaking; }
    bool levelsAvailable() const { return m_levelsAvailable; }

    Q_INVOKABLE void refresh();
    Q_INVOKABLE void refreshLevels();
    Q_INVOKABLE void setEnabled(bool enabled);
    Q_INVOKABLE void setAutomix(bool on);
    Q_INVOKABLE void setAutoFx(bool on);
    Q_INVOKABLE void setAutoTempoMatch(bool on);
    Q_INVOKABLE void setTaste(bool on);
    Q_INVOKABLE void setNotifications(bool on);
    Q_INVOKABLE void setSuggestionMode(bool on);
    Q_INVOKABLE void suggestBlend();
    Q_INVOKABLE void setAnnounceEvery(int n);
    Q_INVOKABLE void setVulgarity(int n);
    Q_INVOKABLE void setLightness(int n);
    Q_INVOKABLE void setRoastIntensity(int n);
    Q_INVOKABLE void setAffection(const QString &level);
    Q_INVOKABLE void setOutroSeconds(double n);
    Q_INVOKABLE void setTasteCooldown(double n);
    Q_INVOKABLE void setAutomixTail(double n);
    Q_INVOKABLE void setAutomixOverlap(double n);
    Q_INVOKABLE void setAutomixLevel(int n);
    Q_INVOKABLE void setAutomixLowpass(int n);
    Q_INVOKABLE void setAutomixSilenceTrim(bool on);
    Q_INVOKABLE void setDuckPercent(int n);
    Q_INVOKABLE void performAction(const QString &action);
    Q_INVOKABLE void setUserName(const QString &name);
    Q_INVOKABLE void setStationName(const QString &name);
    Q_INVOKABLE void mixTwo();
    Q_INVOKABLE void remix();
    Q_INVOKABLE void amAutofade();
    Q_INVOKABLE void amAutofadeFx();
    Q_INVOKABLE void setMixSongA(const QString &v);
    Q_INVOKABLE void setMixSongB(const QString &v);
    Q_INVOKABLE void setMixFileA(const QString &v);
    Q_INVOKABLE void setMixFileB(const QString &v);
    Q_INVOKABLE void setOutputSink(const QString &name);
    Q_INVOKABLE void setEffectsPreset(const QString &name);
    Q_INVOKABLE void refreshSinks();
    Q_INVOKABLE void panicUnDuck();
    Q_INVOKABLE void playFx(const QString &name);
    Q_INVOKABLE void matchTempo();
    Q_INVOKABLE void setTempo(double rate);
    Q_INVOKABLE void testVoice();
    Q_INVOKABLE void roastTrack();
    Q_INVOKABLE void speakNow();
    Q_INVOKABLE void refreshOnToday();
    Q_INVOKABLE void playOnToday();
    Q_INVOKABLE void exportOnToday();

signals:
    void stateChanged();
    void onTodayChanged();
    void levelsChanged();

private:
    void applyStatus(const QJsonObject &status);
    void postControl(const QJsonObject &body);
    void startPolling();

    QNetworkAccessManager *m_net = nullptr;
    QTimer *m_timer = nullptr;
    QTimer *m_levelsTimer = nullptr;
    QString m_baseUrl = QStringLiteral("http://127.0.0.1:8765");

    bool m_online = false;
    bool m_enabled = true;
    bool m_automix = true;
    bool m_autoFx = true;
    bool m_autoTempoMatch = true;
    bool m_taste = true;
    bool m_notifications = true;
    bool m_suggestionMode = false;
    int m_announceEvery = 2;
    int m_vulgarity = 25;
    int m_lightness = 70;
    int m_roastIntensity = 70;
    QString m_affection = QStringLiteral("loving");
    double m_outroSeconds = 12.0;
    double m_tasteCooldown = 60.0;
    double m_automixTail = 6.0;
    double m_automixOverlap = 5.0;
    int m_automixLevel = 55;
    int m_automixLowpass = 1200;
    bool m_automixSilenceTrim = true;
    int m_duckPercent = 25;
    QString m_lastLine;
    QString m_userName = QStringLiteral("Joseph");
    QString m_stationName;
    QString m_mixSongA;
    QString m_mixSongB;
    QString m_mixFileA;
    QString m_mixFileB;
    QStringList m_sinks;
    QStringList m_effectsPresets;
    QString m_outputSink;
    QString m_effectsPreset;
    QString m_lastTrigger;
    QString m_bridgeSource;
    QString m_brainMode = QStringLiteral("unknown");
    QVariantList m_onToday;
    QString m_onTodayStatus;
    QString m_exportStatus;
    bool m_networkConnected = false;
    QString m_title;
    QString m_artist;
    QString m_nextTitle;
    QString m_nextArtist;
    bool m_playing = false;
    QVariantList m_bands;
    int m_peak = 0;
    bool m_speaking = false;
    bool m_levelsAvailable = false;
};
