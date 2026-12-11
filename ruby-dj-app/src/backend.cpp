#include "backend.h"

#include <QDir>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QNetworkAccessManager>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QUrl>

Backend::Backend(QObject *parent)
    : QObject(parent)
    , m_net(new QNetworkAccessManager(this))
    , m_timer(new QTimer(this))
{
    connect(m_timer, &QTimer::timeout, this, &Backend::refresh);
    startPolling();
    refresh();

    // Real spectrum for the visualiser (~30 fps), independent of /status polling.
    m_levelsTimer = new QTimer(this);
    m_levelsTimer->setInterval(33);
    connect(m_levelsTimer, &QTimer::timeout, this, &Backend::refreshLevels);
    m_levelsTimer->start();
    refreshLevels();
}

void Backend::startPolling()
{
    m_timer->setInterval(2000);
    m_timer->start();
}

void Backend::refresh()
{
    QNetworkRequest req(QUrl(m_baseUrl + QStringLiteral("/status")));
    req.setTransferTimeout(1000);
    QNetworkReply *reply = m_net->get(req);
    connect(reply, &QNetworkReply::finished, this, [this, reply]() {
        reply->deleteLater();
        if (reply->error() != QNetworkReply::NoError) {
            if (m_online) {
                m_online = false;
                emit stateChanged();
            }
            return;
        }
        const QJsonDocument doc = QJsonDocument::fromJson(reply->readAll());
        if (!doc.isObject()) {
            return;
        }
        applyStatus(doc.object());
    });
}

void Backend::applyStatus(const QJsonObject &s)
{
    m_online = s.value(QStringLiteral("ok")).toBool(true);
    m_enabled = s.value(QStringLiteral("enabled")).toBool(m_enabled);
    m_title = s.value(QStringLiteral("title")).toString();
    m_artist = s.value(QStringLiteral("artist")).toString();
    m_nextTitle = s.value(QStringLiteral("next_title")).toString();
    m_nextArtist = s.value(QStringLiteral("next_artist")).toString();
    m_playing = s.value(QStringLiteral("is_playing")).toBool(false);
    // Optional live control echoes, if the daemon reports them.
    m_automix = s.value(QStringLiteral("automix")).toBool(m_automix);
    m_autoFx = s.value(QStringLiteral("auto_fx")).toBool(m_autoFx);
    m_autoTempoMatch = s.value(QStringLiteral("auto_tempo_match")).toBool(m_autoTempoMatch);
    m_taste = s.value(QStringLiteral("taste")).toBool(m_taste);
    m_notifications = s.value(QStringLiteral("notifications")).toBool(m_notifications);
    m_suggestionMode = s.value(QStringLiteral("suggestion_mode")).toBool(m_suggestionMode);
    m_announceEvery = s.value(QStringLiteral("announce_every_n_tracks")).toInt(m_announceEvery);
    m_vulgarity = s.value(QStringLiteral("vulgarity")).toInt(m_vulgarity);
    m_lightness = s.value(QStringLiteral("lightness")).toInt(m_lightness);
    m_roastIntensity = s.value(QStringLiteral("roast_intensity")).toInt(m_roastIntensity);
    m_affection = s.value(QStringLiteral("affection")).toString(m_affection);
    m_outroSeconds = s.value(QStringLiteral("outro_seconds")).toDouble(m_outroSeconds);
    m_tasteCooldown = s.value(QStringLiteral("taste_cooldown_seconds")).toDouble(m_tasteCooldown);
    m_automixTail = s.value(QStringLiteral("automix_tail_seconds")).toDouble(m_automixTail);
    m_automixOverlap = s.value(QStringLiteral("automix_overlap_seconds")).toDouble(m_automixOverlap);
    m_automixLevel = s.value(QStringLiteral("automix_level_percent")).toInt(m_automixLevel);
    m_automixLowpass = s.value(QStringLiteral("automix_lowpass_hz")).toInt(m_automixLowpass);
    m_automixSilenceTrim = s.value(QStringLiteral("automix_silence_trim")).toBool(m_automixSilenceTrim);
    m_duckPercent = s.value(QStringLiteral("duck_volume_percent")).toInt(m_duckPercent);
    m_lastLine = s.value(QStringLiteral("last_line")).toString();
    m_userName = s.value(QStringLiteral("user_name")).toString(m_userName);
    m_stationName = s.value(QStringLiteral("station_name")).toString(m_stationName);
    m_outputSink = s.value(QStringLiteral("output_sink")).toString(m_outputSink);
    m_effectsPreset = s.value(QStringLiteral("easyeffects_transition_preset")).toString(m_effectsPreset);
    m_lastTrigger = s.value(QStringLiteral("last_trigger")).toString();
    m_bridgeSource = s.value(QStringLiteral("bridge_source")).toString(m_bridgeSource);
    m_brainMode = s.value(QStringLiteral("brain_mode")).toString(m_brainMode);
    m_networkConnected = s.value(QStringLiteral("network_connected")).toBool(false);
    emit stateChanged();
}

void Backend::postControl(const QJsonObject &body)
{
    QNetworkRequest req(QUrl(m_baseUrl + QStringLiteral("/control")));
    req.setHeader(QNetworkRequest::ContentTypeHeader, QStringLiteral("application/json"));
    req.setTransferTimeout(30000);
    const QByteArray payload = QJsonDocument(body).toJson(QJsonDocument::Compact);
    QNetworkReply *reply = m_net->post(req, payload);
    connect(reply, &QNetworkReply::finished, this, [this, reply]() {
        reply->deleteLater();
        if (reply->error() != QNetworkReply::NoError) {
            return;
        }
        const QJsonDocument doc = QJsonDocument::fromJson(reply->readAll());
        if (doc.isObject()) {
            applyStatus(doc.object());
        }
    });
    // Sign-off/return take several seconds; refresh afterwards anyway.
    QTimer::singleShot(1500, this, &Backend::refresh);
}

void Backend::setEnabled(bool enabled)
{
    m_enabled = enabled;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("enabled"), enabled}});
}

void Backend::setAutomix(bool on)
{
    m_automix = on;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("automix"), on}});
}

void Backend::setAutoFx(bool on)
{
    m_autoFx = on;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("auto_fx"), on}});
}

void Backend::setAutoTempoMatch(bool on)
{
    m_autoTempoMatch = on;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("auto_tempo_match"), on}});
}

void Backend::setTaste(bool on)
{
    m_taste = on;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("taste"), on}});
}

void Backend::setNotifications(bool on)
{
    m_notifications = on;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("notifications"), on}});
}

void Backend::setSuggestionMode(bool on)
{
    m_suggestionMode = on;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("suggestion_mode"), on}});
}

void Backend::suggestBlend() { performAction(QStringLiteral("suggest_blend")); }

void Backend::setAnnounceEvery(int n)
{
    if (n < 1) {
        n = 1;
    }
    m_announceEvery = n;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("announce_every_n_tracks"), n}});
}

void Backend::setVulgarity(int n)
{
    m_vulgarity = qBound(0, n, 100);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("vulgarity"), m_vulgarity}});
}

void Backend::setLightness(int n)
{
    m_lightness = qBound(0, n, 100);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("lightness"), m_lightness}});
}

void Backend::setRoastIntensity(int n)
{
    m_roastIntensity = qBound(0, n, 100);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("roast_intensity"), m_roastIntensity}});
}

void Backend::setAffection(const QString &level)
{
    const QString value = level.trimmed().toLower();
    if (value != QStringLiteral("none") && value != QStringLiteral("friendly")
        && value != QStringLiteral("warm") && value != QStringLiteral("loving")) {
        return;
    }
    m_affection = value;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("affection"), m_affection}});
}

void Backend::setOutroSeconds(double n)
{
    m_outroSeconds = qBound(0.0, n, 60.0);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("outro_seconds"), m_outroSeconds}});
}

void Backend::setTasteCooldown(double n)
{
    m_tasteCooldown = qBound(0.0, n, 3600.0);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("taste_cooldown_seconds"), m_tasteCooldown}});
}

void Backend::setAutomixTail(double n)
{
    m_automixTail = qBound(1.0, n, 30.0);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("automix_tail_seconds"), m_automixTail}});
}

void Backend::setAutomixOverlap(double n)
{
    m_automixOverlap = qBound(0.5, n, 30.0);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("automix_overlap_seconds"), m_automixOverlap}});
}

void Backend::setAutomixLevel(int n)
{
    m_automixLevel = qBound(0, n, 100);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("automix_level_percent"), m_automixLevel}});
}

void Backend::setAutomixLowpass(int n)
{
    m_automixLowpass = qBound(200, n, 20000);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("automix_lowpass_hz"), m_automixLowpass}});
}

void Backend::setAutomixSilenceTrim(bool on)
{
    m_automixSilenceTrim = on;
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("automix_silence_trim"), on}});
}

void Backend::setDuckPercent(int n)
{
    m_duckPercent = qBound(0, n, 100);
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("duck_volume_percent"), m_duckPercent}});
}

void Backend::performAction(const QString &action)
{
    postControl(QJsonObject{{QStringLiteral("action"), action}});
    QTimer::singleShot(2000, this, &Backend::refresh);
}

void Backend::speakNow() { performAction(QStringLiteral("speak_now")); }
void Backend::roastTrack() { performAction(QStringLiteral("roast_track")); }
void Backend::testVoice() { performAction(QStringLiteral("test_voice")); }
void Backend::panicUnDuck() { performAction(QStringLiteral("panic_un_duck")); }

void Backend::setUserName(const QString &name)
{
    m_userName = name.trimmed().isEmpty() ? QStringLiteral("Joseph") : name.trimmed();
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("user_name"), m_userName}});
}

void Backend::setStationName(const QString &name)
{
    m_stationName = name.trimmed().isEmpty() ? QStringLiteral("Silver Star Radio") : name.trimmed();
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("station_name"), m_stationName}});
}

void Backend::setOutputSink(const QString &name)
{
    m_outputSink = name.trimmed();
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("output_sink"), m_outputSink}});
}

void Backend::setEffectsPreset(const QString &name)
{
    m_effectsPreset = name.trimmed();
    emit stateChanged();
    postControl(QJsonObject{{QStringLiteral("easyeffects_transition_preset"), m_effectsPreset}});
}

void Backend::refreshSinks()
{
    // GET /sinks
    QNetworkRequest req(QUrl(m_baseUrl + QStringLiteral("/sinks")));
    req.setTransferTimeout(2000);
    QNetworkReply *reply = m_net->get(req);
    connect(reply, &QNetworkReply::finished, this, [this, reply]() {
        reply->deleteLater();
        const QJsonDocument doc = QJsonDocument::fromJson(reply->readAll());
        QStringList list;
        const QJsonArray arr = doc.object().value(QStringLiteral("sinks")).toArray();
        for (const QJsonValue &v : arr) {
            const QJsonObject o = v.toObject();
            const QString name = o.value(QStringLiteral("name")).toString();
            const QString desc = o.value(QStringLiteral("description")).toString();
            list.append(desc.isEmpty() ? name : (name + QStringLiteral(" — ") + desc));
        }
        m_sinks = list;
        emit stateChanged();
    });

    // GET /easyeffects
    QNetworkRequest req2(QUrl(m_baseUrl + QStringLiteral("/easyeffects")));
    req2.setTransferTimeout(2000);
    QNetworkReply *reply2 = m_net->get(req2);
    connect(reply2, &QNetworkReply::finished, this, [this, reply2]() {
        reply2->deleteLater();
        const QJsonDocument doc = QJsonDocument::fromJson(reply2->readAll());
        QStringList list;
        const QJsonArray arr = doc.object().value(QStringLiteral("presets")).toArray();
        for (const QJsonValue &v : arr) list.append(v.toString());
        m_effectsPresets = list;
        emit stateChanged();
    });
}

void Backend::remix()
{
    QJsonObject body{{QStringLiteral("action"), QStringLiteral("remix")},
                     {QStringLiteral("source"), m_mixFileA}};
    postControl(body);
}

void Backend::amAutofade()
{
    QJsonArray sources;
    if (!m_mixFileA.isEmpty()) { sources.append(m_mixFileA); }
    if (!m_mixFileB.isEmpty()) { sources.append(m_mixFileB); }
    QJsonObject body{{QStringLiteral("action"), QStringLiteral("josephs_am_autofade")},
                     {QStringLiteral("sources"), sources},
                     {QStringLiteral("silence_trim"), true},
                     {QStringLiteral("tempo_match"), true},
                     {QStringLiteral("equal_power"), true}};
    postControl(body);
    QTimer::singleShot(2000, this, &Backend::refresh);
}

void Backend::amAutofadeFx()
{
    QJsonArray sources;
    if (!m_mixFileA.isEmpty()) { sources.append(m_mixFileA); }
    if (!m_mixFileB.isEmpty()) { sources.append(m_mixFileB); }
    QJsonArray transitions{
        QStringLiteral("equal_power"), QStringLiteral("warm"),
        QStringLiteral("quick"), QStringLiteral("slow"),
        QStringLiteral("dream"), QStringLiteral("smooth")};
    QJsonArray effects{
        QStringLiteral("warm"), QStringLiteral("bass_boost"),
        QStringLiteral("echo"), QStringLiteral("vocal_boost"),
        QStringLiteral("clarity"), QStringLiteral("wide")};
    QJsonObject body{{QStringLiteral("action"), QStringLiteral("josephs_am_autofade")},
                     {QStringLiteral("sources"), sources},
                     {QStringLiteral("silence_trim"), true},
                     {QStringLiteral("tempo_match"), true},
                     {QStringLiteral("transition_style"), QStringLiteral("mixed")},
                     {QStringLiteral("transitions"), transitions},
                     {QStringLiteral("effects"), effects},
                     {QStringLiteral("effect_mode"), QStringLiteral("rotate")},
                     {QStringLiteral("output"), QDir::homePath() + QStringLiteral("/Music/DJ Ruby/Autofade/josephs_am_autofade_fx.m4a")}};
    postControl(body);
    QTimer::singleShot(2000, this, &Backend::refresh);
}

void Backend::mixTwo()
{
    QJsonObject body{{QStringLiteral("action"), QStringLiteral("mix_two")},
                     {QStringLiteral("song_a"), m_mixSongA},
                     {QStringLiteral("song_b"), m_mixSongB},
                     {QStringLiteral("audio_a"), m_mixFileA},
                     {QStringLiteral("audio_b"), m_mixFileB}};
    postControl(body);
}

void Backend::setMixSongA(const QString &v) { m_mixSongA = v; emit stateChanged(); }
void Backend::setMixSongB(const QString &v) { m_mixSongB = v; emit stateChanged(); }
void Backend::setMixFileA(const QString &v) { m_mixFileA = v; emit stateChanged(); }
void Backend::setMixFileB(const QString &v) { m_mixFileB = v; emit stateChanged(); }

void Backend::playFx(const QString &name)
{
    postControl(QJsonObject{{QStringLiteral("action"), QStringLiteral("fx")},
                            {QStringLiteral("name"), name}});
}

void Backend::matchTempo() { postControl(QJsonObject{{QStringLiteral("action"), QStringLiteral("match_tempo")}}); }
void Backend::setTempo(double rate) { postControl(QJsonObject{{QStringLiteral("action"), QStringLiteral("set_tempo")},
                                                              {QStringLiteral("rate"), rate}}); }


void Backend::refreshLevels()
{
    QNetworkRequest req(QUrl(m_baseUrl + QStringLiteral("/levels")));
    req.setTransferTimeout(500);
    QNetworkReply *reply = m_net->get(req);
    connect(reply, &QNetworkReply::finished, this, [this, reply]() {
        reply->deleteLater();
        if (reply->error() != QNetworkReply::NoError) {
            if (m_levelsAvailable || !m_bands.isEmpty()) {
                m_levelsAvailable = false;
                m_bands = QVariantList(24, 0);
                m_peak = 0;
                m_speaking = false;
                emit levelsChanged();
            }
            return;
        }
        const QJsonDocument doc = QJsonDocument::fromJson(reply->readAll());
        if (!doc.isObject()) return;
        const QJsonObject s = doc.object();

        QVariantList bands;
        const QJsonArray arr = s.value(QStringLiteral("bands")).toArray();
        for (const QJsonValue &v : arr) bands.append(v.toInt());
        while (bands.size() < 24) bands.append(0);
        while (bands.size() > 24) bands.removeLast();

        const int peak = s.value(QStringLiteral("peak")).toInt();
        const bool speaking = s.value(QStringLiteral("speaking")).toBool();
        const bool available = s.value(QStringLiteral("available")).toBool(true);

        if (bands == m_bands && peak == m_peak && speaking == m_speaking && available == m_levelsAvailable)
            return;
        m_bands = bands;
        m_peak = peak;
        m_speaking = speaking;
        m_levelsAvailable = available;
        emit levelsChanged();
    });
}

void Backend::refreshOnToday()
{
    QNetworkRequest req(QUrl(m_baseUrl + QStringLiteral("/on_today")));
    req.setTransferTimeout(3000);
    QNetworkReply *reply = m_net->get(req);
    connect(reply, &QNetworkReply::finished, this, [this, reply]() {
        reply->deleteLater();
        if (reply->error() != QNetworkReply::NoError) {
            m_onTodayStatus = QStringLiteral("On Today unavailable");
            emit onTodayChanged();
            return;
        }
        const QJsonDocument doc = QJsonDocument::fromJson(reply->readAll());
        if (!doc.isObject()) { return; }
        const QJsonObject mix = doc.object().value(QStringLiteral("mix")).toObject();
        const QJsonArray tracks = mix.value(QStringLiteral("tracks")).toArray();
        QVariantList rows;
        for (const QJsonValue &v : tracks) {
            const QJsonObject t = v.toObject();
            QString title = t.value(QStringLiteral("title")).toString();
            QString artist = t.value(QStringLiteral("artist")).toString();
            QString source = t.value(QStringLiteral("source")).toString();
            QString query = t.value(QStringLiteral("query")).toString();
            QString origin = t.value(QStringLiteral("origin")).toString();
            bool youtube = source == QStringLiteral("youtube");
            QString badge = youtube ? QStringLiteral("YouTube") : QStringLiteral("Apple Music");
            QString display = title.isEmpty()
                ? (query.isEmpty() ? QStringLiteral("(mystery track)") : query)
                : (artist.isEmpty() ? title : title + QStringLiteral(" — ") + artist);
            QVariantMap row;
            row[QStringLiteral("title")] = title;
            row[QStringLiteral("artist")] = artist;
            row[QStringLiteral("source")] = source;
            row[QStringLiteral("sourceBadge")] = badge;
            row[QStringLiteral("origin")] = origin;
            row[QStringLiteral("display")] = display;
            row[QStringLiteral("query")] = query;
            rows.append(row);
        }
        m_onToday = rows;
        m_onTodayStatus = rows.isEmpty()
            ? QStringLiteral("On Today isn't built yet")
            : QStringLiteral("%1 tracks ready").arg(rows.size());
        emit onTodayChanged();
    });
}

void Backend::playOnToday()
{
    postControl(QJsonObject{{QStringLiteral("action"), QStringLiteral("play_on_today")}});
    QTimer::singleShot(1500, this, &Backend::refreshOnToday);
}

void Backend::exportOnToday()
{
    m_exportStatus = QStringLiteral("Rendering offline mix…");
    emit onTodayChanged();
    QNetworkRequest req(QUrl(m_baseUrl + QStringLiteral("/control")));
    req.setHeader(QNetworkRequest::ContentTypeHeader, QStringLiteral("application/json"));
    req.setTransferTimeout(600000);   // offline render can take minutes
    QJsonObject body;
    body[QStringLiteral("action")] = QStringLiteral("export_mix");
    body[QStringLiteral("mode")] = QStringLiteral("gapless");
    body[QStringLiteral("format")] = QStringLiteral("m4a");
    QNetworkReply *reply = m_net->post(req, QJsonDocument(body).toJson(QJsonDocument::Compact));
    connect(reply, &QNetworkReply::finished, this, [this, reply]() {
        reply->deleteLater();
        if (reply->error() != QNetworkReply::NoError) {
            m_exportStatus = QStringLiteral("Export failed");
            emit onTodayChanged();
            return;
        }
        const QJsonDocument doc = QJsonDocument::fromJson(reply->readAll());
        if (!doc.isObject()) { return; }
        // `postControl`-style wrapper may nest `export`; read from snapshot `export`.
        const QJsonObject obj = doc.object();
        QJsonObject result = obj.value(QStringLiteral("export")).toObject();
        if (result.isEmpty()) { result = obj; }
        if (result.value(QStringLiteral("ok")).toBool()) {
            QString out = result.value(QStringLiteral("output")).toString();
            m_exportStatus = out.isEmpty()
                ? QStringLiteral("Export complete")
                : QStringLiteral("Exported: %1").arg(out);
        } else {
            QString err = result.value(QStringLiteral("error")).toString();
            if (err.isEmpty()) { err = QStringLiteral("render failed or nothing rendered"); }
            m_exportStatus = QStringLiteral("Export failed: %1").arg(err);
        }
        emit onTodayChanged();
    });
}
