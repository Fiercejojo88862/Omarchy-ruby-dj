// ==UserScript==
// @name         Apple Music → DJ Cara Queue Bridge
// @namespace    ruby.dj-cara.apple-music
// @version      2.6.0
// @description  Sends MusicKit/DOM playback telemetry and the next queued track to DJ Cara.
// @author       Joseph / Ruby
// @match        https://music.apple.com/*
// @grant        GM_xmlhttpRequest
// @grant        unsafeWindow
// @connect      127.0.0.1
// @run-at       document-idle
// @noframes
// ==/UserScript==

(function () {
    "use strict";

    const WS_URL = "ws://127.0.0.1:8765/ws";
    const HTTP_URL = "http://127.0.0.1:8765/state";
    const RECONNECT_MIN_MS = 1000;
    const RECONNECT_MAX_MS = 30000;
    const MUSICKIT_POLL_MS = 1000;
    const STATE_TICK_MS = 1000;
    const PAUSED_HEARTBEAT_MS = 5000;
    const DOM_NEXT_CACHE_MS = 2000;
    const HTTP_ERROR_LOG_MS = 30000;
    const LOG_PREFIX = "[DJ Ruby]";

    const HEADING_RE = /^(playing next|up next|next)$/i;
    const HEADING_PREFIX_RE = /^(playing next|up next|next)\b/i;
    const QUEUE_SELECTORS = [
        '[data-testid*="up-next" i]',
        '[data-testid*="upnext" i]',
        '[data-testid*="queue" i]',
        '[class*="up-next" i]',
        '[class*="upnext" i]',
        '[class*="queue" i]',
        '[aria-label*="playing next" i]',
        '[aria-label*="up next" i]',
        "amp-lcd-queue",
    ];
    const ROW_SELECTOR_TIERS = [
        'li,[role="row"]',
        '[data-testid*="track" i],[data-testid*="song" i]',
        '[class*="queue-item" i],[class*="track-row" i],[class*="song-row" i]',
    ];
    const PLAYER_SELECTORS = [
        "amp-lcd",
        '[data-testid*="player-bar" i]',
        '[data-testid*="lcd" i]',
        '[class*="player-bar" i]',
        '[class*="lcd" i]',
        '[class*="now-playing" i]',
    ];
    const TITLE_SELECTORS = [
        '[data-testid*="lcd-title" i]',
        '[data-testid*="now-playing-title" i]',
        ".lcd-meta__title",
        '[class*="lcd-meta" i] [class*="title" i]',
        '[class*="now-playing" i] [class*="title" i]',
        '[class*="player" i] [class*="title" i]',
    ];
    const ARTIST_SELECTORS = [
        '[data-testid*="lcd-artist" i]',
        '[data-testid*="now-playing-artist" i]',
        ".lcd-meta__secondary",
        '[class*="lcd-meta" i] [class*="artist" i]',
        '[class*="now-playing" i] [class*="artist" i]',
        '[class*="player" i] [class*="artist" i]',
    ];
    const TIME_SELECTORS = [
        '[data-testid*="elapsed" i]',
        '[data-testid*="remaining" i]',
        '[data-testid*="duration" i]',
        '[class*="elapsed" i]',
        '[class*="remaining" i]',
        '[class*="duration" i]',
        '[class*="time" i]',
        "time",
    ];

    let socket = null;
    let reconnectTimer = null;
    let reconnectDelay = RECONNECT_MIN_MS;
    let httpInFlight = false;
    let pendingHttpPayload = null;
    let httpFailureLoggedAt = 0;
    let httpFallbackLogged = false;

    let musicKit = null;
    let musicKitPolling = false;
    let lastSentSignature = "";
    let lastSentAt = 0;
    let lastDomNext = null;
    let lastDomNextAt = 0;
    let lastDomNextKey = "";
    let lastDiagAt = 0;
    let audioTrackOffset = null;
    let audioTrackTitle = "";

    // ---------------------------------------------------------------------
    // Generic helpers
    // ---------------------------------------------------------------------

    function cleanText(value) {
        return (value || "").replace(/\s+/g, " ").trim();
    }

    // Apple Music's LCD sometimes concatenates "Title Artist" and duplicates
    // the secondary line for its marquee. Normalize both before shipping.
    const JUNK_TITLES = /^(playing next|up next|next|queue|now playing)$/i;

    function sanitizeArtist(raw) {
        let artist = cleanText(raw);
        if (!artist) {
            return "";
        }
        for (const separator of [" \u2014 ", " \u2013 ", " - "]) {
            const index = artist.indexOf(separator);
            if (index > 0) {
                artist = artist.slice(0, index).trim();
                break;
            }
        }
        // Collapse an exactly doubled string ("X" + "X").
        const half = Math.floor(artist.length / 2);
        if (
            artist.length % 2 === 0 &&
            artist.slice(0, half).toLowerCase() === artist.slice(half).toLowerCase()
        ) {
            artist = artist.slice(0, half).trim();
        }
        return artist.slice(0, 300);
    }

    function sanitizeTitleArtist(rawTitle, rawArtist) {
        let title = cleanText(rawTitle);
        let artist = sanitizeArtist(rawArtist);
        if (!title || JUNK_TITLES.test(title)) {
            title = "";
        }
        if (title && artist) {
            const loweredTitle = title.toLowerCase();
            const loweredArtist = artist.toLowerCase();
            if (
                loweredTitle.length > loweredArtist.length + 1 &&
                loweredTitle.endsWith(" " + loweredArtist)
            ) {
                title = title.slice(0, title.length - artist.length).trim();
            } else if (loweredTitle === loweredArtist) {
                title = "";
            }
        }
        // "Title — Artist" packed into one string by the LCD.
        if (title) {
            for (const separator of [" \u2014 ", " \u2013 ", " - "]) {
                const index = title.indexOf(separator);
                if (index > 0) {
                    const head = title.slice(0, index).trim();
                    const tail = title.slice(index + separator.length).trim();
                    if (!artist && tail.length < 120) {
                        artist = sanitizeArtist(tail);
                    }
                    title = head;
                    break;
                }
            }
        }
        return { title: title.slice(0, 300), artist };
    }

    function finiteNumber(value) {
        const number = Number(value);
        return Number.isFinite(number) ? number : null;
    }

    function positiveNumber(value) {
        const number = finiteNumber(value);
        return number !== null && number >= 0 ? number : null;
    }

    function isVisible(element) {
        if (!(element instanceof Element)) {
            return false;
        }
        try {
            const style = window.getComputedStyle(element);
            if (
                style.display === "none" ||
                style.visibility === "hidden" ||
                style.visibility === "collapse" ||
                Number.parseFloat(style.opacity || "1") === 0
            ) {
                return false;
            }
            const rect = element.getBoundingClientRect();
            return rect.width > 0 && rect.height > 0;
        } catch (_error) {
            return false;
        }
    }

    function deepQueryAll(selector, root) {
        const results = [];
        const seen = new Set();
        const start = root || document;

        function walk(node) {
            if (!node || typeof node.querySelectorAll !== "function") {
                return;
            }
            try {
                for (const element of node.querySelectorAll(selector)) {
                    if (!seen.has(element)) {
                        seen.add(element);
                        results.push(element);
                    }
                }
            } catch (_error) {
                return;
            }
            let descendants;
            try {
                descendants = node.querySelectorAll("*");
            } catch (_error) {
                return;
            }
            for (const element of descendants) {
                if (element.shadowRoot) {
                    walk(element.shadowRoot);
                }
            }
        }

        walk(start);
        return results;
    }

    function firstVisibleText(root, selectors) {
        for (const selector of selectors) {
            for (const element of deepQueryAll(selector, root)) {
                if (!isVisible(element)) {
                    continue;
                }
                const text = cleanText(element.textContent);
                if (text) {
                    return text;
                }
            }
        }
        return "";
    }

    function uniqueVisibleRoots(roots) {
        const output = [];
        const seen = new Set();
        for (const root of roots) {
            if (!root || seen.has(root) || !isVisible(root)) {
                continue;
            }
            seen.add(root);
            output.push(root);
        }
        return output;
    }

    // ---------------------------------------------------------------------
    // MusicKit access (page context, lazily loaded)
    // ---------------------------------------------------------------------

    function getPageWindow() {
        try {
            if (typeof unsafeWindow !== "undefined" && unsafeWindow) {
                return unsafeWindow;
            }
        } catch (_error) {
            // Fall through to wrappedJSObject/window.
        }
        try {
            if (window.wrappedJSObject) {
                return window.wrappedJSObject;
            }
        } catch (_error) {
            // Fall through to window.
        }
        return window;
    }

    function findMusicKitInstance() {
        const pageWindow = getPageWindow();
        const candidates = [pageWindow && pageWindow.MusicKit, window.MusicKit];
        for (const candidate of candidates) {
            if (!candidate) {
                continue;
            }
            try {
                if (typeof candidate.getInstance === "function") {
                    const instance = candidate.getInstance();
                    if (instance) {
                        return instance;
                    }
                }
                if (candidate.player) {
                    return candidate.player;
                }
            } catch (_error) {
                // MusicKit can throw while it is still initialising.
            }
        }
        return null;
    }

    function pollMusicKit() {
        if (musicKit || musicKitPolling) {
            return;
        }
        musicKitPolling = true;
        try {
            const instance = findMusicKitInstance();
            if (instance) {
                musicKit = instance;
                attachMusicKitListeners(instance);
                console.info(`${LOG_PREFIX} MusicKit instance found`);
                emitPlaybackState(true);
            }
        } finally {
            musicKitPolling = false;
        }
    }

    function attachMusicKitListeners(instance) {
        const events = [
            "nowPlayingItemDidChange",
            "playbackStateDidChange",
            "queueItemsDidChange",
            "queuePositionDidChange",
        ];
        for (const eventName of events) {
            try {
                if (typeof instance.addEventListener === "function") {
                    instance.addEventListener(eventName, () => emitPlaybackState(true));
                }
            } catch (_error) {
                // Optional event support differs between MusicKit versions.
            }
        }
    }

    function readMediaItem(item) {
        if (!item) {
            return { title: "", artist: "", album: "" };
        }
        const attributes = item.attributes || {};
        return {
            title: cleanText(
                item.title || attributes.name || attributes.title || item.name
            ),
            artist: cleanText(
                item.artistName ||
                    attributes.artistName ||
                    attributes.artist ||
                    item.artist
            ),
            album: cleanText(
                item.albumName ||
                    attributes.albumName ||
                    attributes.album ||
                    item.album
            ),
        };
    }

    function itemId(item) {
        if (!item) {
            return "";
        }
        return (
            item.id ||
            item.playId ||
            (item.attributes && item.attributes.playParams
                ? item.attributes.playParams.id
                : "") ||
            ""
        );
    }

    function readMusicKitNext(instance, currentItem) {
        let nextItem = null;
        let items = null;
        let position = null;
        const queue = instance.queue || (instance.player && instance.player.queue);
        if (queue) {
            if (queue.nextItem) {
                nextItem = queue.nextItem;
            }
            if (Array.isArray(queue.items)) {
                items = queue.items;
            }
            if (Number.isInteger(queue.position)) {
                position = queue.position;
            } else if (Number.isInteger(queue.index)) {
                position = queue.index;
            }
        }

        if (!nextItem && Array.isArray(items) && items.length > 0) {
            let currentIndex = position;
            if (!Number.isInteger(currentIndex) && currentItem) {
                const currentId = itemId(currentItem);
                const currentMeta = readMediaItem(currentItem);
                currentIndex = items.findIndex((item) => {
                    if (item === currentItem) {
                        return true;
                    }
                    if (currentId && itemId(item) === currentId) {
                        return true;
                    }
                    const meta = readMediaItem(item);
                    return (
                        meta.title === currentMeta.title &&
                        meta.artist === currentMeta.artist
                    );
                });
            }
            if (
                Number.isInteger(currentIndex) &&
                currentIndex >= 0 &&
                currentIndex + 1 < items.length
            ) {
                nextItem = items[currentIndex + 1];
            }
        }

        if (!nextItem) {
            nextItem =
                instance.nextPlayableItem ||
                (instance.player && instance.player.nextPlayableItem);
        }
        return nextItem ? readMediaItem(nextItem) : { title: "", artist: "" };
    }

    function readMusicKitState() {
        if (!musicKit) {
            return null;
        }
        try {
            const player = musicKit.player || musicKit;
            const item = musicKit.nowPlayingItem || player.nowPlayingItem;
            let meta = readMediaItem(item);
            if (!meta.title || JUNK_TITLES.test(meta.title)) {
                const session = readMediaSession();
                meta = {
                    title: session.title,
                    artist: session.artist,
                    album: session.album,
                };
            }
            const cleaned = sanitizeTitleArtist(meta.title, meta.artist);
            meta = {
                title: cleaned.title,
                artist: cleaned.artist,
                album: meta.album || "",
            };
            if (!meta.title) {
                return null;
            }

            let position = positiveNumber(
                musicKit.currentPlaybackTime !== undefined
                    ? musicKit.currentPlaybackTime
                    : player.currentPlaybackTime
            );
            let duration = positiveNumber(
                musicKit.currentPlaybackDuration !== undefined
                    ? musicKit.currentPlaybackDuration
                    : player.currentPlaybackDuration
            );
            let remaining = finiteNumber(
                musicKit.currentPlaybackTimeRemaining !== undefined
                    ? musicKit.currentPlaybackTimeRemaining
                    : player.currentPlaybackTimeRemaining
            );
            if (remaining !== null) {
                remaining = Math.abs(remaining);
            }
            if (duration !== null && duration <= 0) {
                duration = null;
            }
            if (position !== null && duration !== null) {
                position = Math.min(position, duration);
            }
            if (remaining === null && duration !== null && position !== null) {
                remaining = Math.max(0, duration - position);
            }
            if (duration === null && position !== null && remaining !== null) {
                duration = position + remaining;
            }

            let isPlaying = null;
            if (typeof musicKit.isPlaying === "boolean") {
                isPlaying = musicKit.isPlaying;
            } else if (typeof musicKit.is_playing === "boolean") {
                isPlaying = musicKit.is_playing;
            } else if (typeof player.isPlaying === "boolean") {
                isPlaying = player.isPlaying;
            } else if (typeof musicKit.playbackState === "number") {
                if (musicKit.playbackState === 2) {
                    isPlaying = true;
                } else if ([3, 4, 5].includes(musicKit.playbackState)) {
                    isPlaying = false;
                }
            }

            let next = readMusicKitNext(musicKit, item);
            if (!next.title) {
                next = readPlayingNextCached(meta.title, meta.artist);
            }
            return {
                source: "musickit",
                title: meta.title,
                artist: meta.artist,
                album: meta.album,
                position,
                duration,
                remaining,
                is_playing: isPlaying,
                next_title: next.title || "",
                next_artist: next.artist || "",
            };
        } catch (error) {
            console.info(`${LOG_PREFIX} MusicKit read failed:`, error);
            return null;
        }
    }

    // ---------------------------------------------------------------------
    // DOM fallbacks: player bar, scrubber, time displays, Playing Next
    // ---------------------------------------------------------------------

    function findQueueRoots() {
        const roots = [];
        const headings = deepQueryAll(
            'h1,h2,h3,h4,h5,h6,[role="heading"],[aria-label*="playing next" i],[aria-label*="up next" i]'
        );
        for (const heading of headings) {
            if (!isVisible(heading)) {
                continue;
            }
            const text = cleanText(
                heading.textContent || heading.getAttribute("aria-label")
            );
            if (!HEADING_PREFIX_RE.test(text)) {
                continue;
            }
            let container = heading;
            for (let depth = 0; depth < 7 && container.parentElement; depth += 1) {
                container = container.parentElement;
                if (findRowCandidates(container).length > 0) {
                    roots.push(container);
                    break;
                }
            }
        }
        for (const selector of QUEUE_SELECTORS) {
            for (const element of deepQueryAll(selector)) {
                roots.push(element);
            }
        }
        return uniqueVisibleRoots(roots);
    }

    function findRowCandidates(root) {
        const candidates = [];
        const seen = new Set();
        for (const tier of ROW_SELECTOR_TIERS) {
            for (const row of deepQueryAll(tier, root)) {
                if (!row || seen.has(row) || !isVisible(row)) {
                    continue;
                }
                if (
                    row.matches(
                        '[aria-current="true"],[data-testid*="now-playing" i]'
                    ) ||
                    row.querySelector('[aria-current="true"]')
                ) {
                    continue;
                }
                const text = cleanText(row.innerText || row.textContent);
                if (!text || HEADING_RE.test(text)) {
                    continue;
                }
                seen.add(row);
                candidates.push(row);
            }
            if (candidates.length > 0) {
                break;
            }
        }
        return candidates;
    }

    function extractTrack(row) {
        const links = Array.from(row.querySelectorAll("a[href]"));
        const songLink = links.find((link) =>
            /\/song\//i.test(link.getAttribute("href") || "")
        );
        const albumLink = links.find((link) =>
            /\/album\//i.test(link.getAttribute("href") || "")
        );
        const artistLink = links.find((link) =>
            /\/artist\//i.test(link.getAttribute("href") || "")
        );

        const titleElement =
            row.querySelector(
                '[data-testid*="track-title" i],[data-testid*="song-title" i],[class*="song-name" i],[class*="track-title" i],[class*="title" i]'
            ) ||
            songLink ||
            albumLink;
        const artistElement =
            row.querySelector(
                '[data-testid*="artist" i],[class*="artist" i],[class*="subtitle" i]'
            ) || artistLink;

        let title = cleanText(titleElement && titleElement.textContent);
        let artist = cleanText(artistElement && artistElement.textContent);
        const ariaLabel = cleanText(row.getAttribute("aria-label"));

        if (!title && ariaLabel) {
            const byMatch = ariaLabel.match(/^(.+?)\s+by\s+(.+)$/i);
            if (byMatch) {
                title = cleanText(byMatch[1]);
                artist = artist || cleanText(byMatch[2]);
            } else {
                title = ariaLabel;
            }
        }
        if (!title) {
            title = cleanText(row.innerText || row.textContent);
        }
        if (title.length > 300) {
            title = title.slice(0, 300);
        }
        if (!artist && title) {
            const rowText = cleanText(row.innerText || row.textContent);
            if (rowText.toLowerCase().startsWith(title.toLowerCase())) {
                const remainder = cleanText(rowText.slice(title.length));
                const firstLine = remainder.split(/\s{2,}|\n/)[0];
                if (
                    firstLine &&
                    firstLine.length < 200 &&
                    !/^play\b/i.test(firstLine)
                ) {
                    artist = firstLine;
                }
            }
        }
        artist = artist.slice(0, 300);

        if (!title || title.length < 1) {
            return null;
        }
        if (HEADING_RE.test(title)) {
            return null;
        }
        const cleaned = sanitizeTitleArtist(title, artist);
        if (!cleaned.title) {
            return null;
        }
        return cleaned;
    }

    function sameTrack(track, title, artist) {
        if (!track || !title) {
            return false;
        }
        if (cleanText(track.title).toLowerCase() !== cleanText(title).toLowerCase()) {
            return false;
        }
        if (
            artist &&
            track.artist &&
            cleanText(track.artist).toLowerCase() !== cleanText(artist).toLowerCase()
        ) {
            return false;
        }
        return true;
    }

    function readPlayingNext(currentTitle, currentArtist) {
        for (const root of findQueueRoots()) {
            for (const row of findRowCandidates(root)) {
                const track = extractTrack(row);
                if (!track) {
                    continue;
                }
                if (sameTrack(track, currentTitle, currentArtist)) {
                    continue;
                }
                return track;
            }
        }
        return null;
    }

    function readPlayingNextCached(currentTitle, currentArtist) {
        const now = Date.now();
        const key = `${cleanText(currentTitle).toLowerCase()}|${cleanText(
            currentArtist
        ).toLowerCase()}`;
        if (now - lastDomNextAt < DOM_NEXT_CACHE_MS && key === lastDomNextKey) {
            return lastDomNext || { title: "", artist: "" };
        }
        lastDomNext = readPlayingNext(currentTitle, currentArtist);
        lastDomNextAt = now;
        lastDomNextKey = key;
        return lastDomNext || { title: "", artist: "" };
    }

    function findPlayerRoot() {
        for (const selector of PLAYER_SELECTORS) {
            for (const element of deepQueryAll(selector)) {
                if (!isVisible(element)) {
                    continue;
                }
                const text = cleanText(element.innerText || element.textContent);
                const hasPlayControl = deepQueryAll(
                    'button[aria-label*="pause" i],button[aria-label*="play" i],[role="slider"]',
                    element
                ).length;
                if (hasPlayControl || /\d{1,2}:\d{2}/.test(text)) {
                    return element;
                }
            }
        }
        return null;
    }

    function parseClock(value) {
        const match = cleanText(value).match(
            /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/
        );
        if (!match) {
            return null;
        }
        if (match[3] !== undefined) {
            return (
                Number(match[1]) * 3600 +
                Number(match[2]) * 60 +
                Number(match[3])
            );
        }
        return Number(match[1]) * 60 + Number(match[2]);
    }

    function readDomPlaybackFlag(root) {
        for (const selector of [
            'button[aria-label*="pause" i]',
            '[role="button"][aria-label*="pause" i]',
            '[data-testid*="pause" i]',
        ]) {
            if (deepQueryAll(selector, root).some(isVisible)) {
                return true;
            }
        }
        for (const selector of [
            'button[aria-label*="play" i]',
            '[role="button"][aria-label*="play" i]',
            '[data-testid*="play" i]',
        ]) {
            if (deepQueryAll(selector, root).some(isVisible)) {
                return false;
            }
        }
        return null;
    }

    function readMediaSession() {
        const empty = { title: "", artist: "", album: "", isPlaying: null };
        try {
            const pageWindow = getPageWindow();
            const session =
                (pageWindow && pageWindow.navigator
                    ? pageWindow.navigator.mediaSession
                    : null) ||
                (navigator ? navigator.mediaSession : null);
            if (!session) {
                return empty;
            }
            const metadata = session.metadata;
            let isPlaying = null;
            if (session.playbackState === "playing") {
                isPlaying = true;
            } else if (session.playbackState === "paused") {
                isPlaying = false;
            }
            return {
                title: cleanText(metadata && metadata.title),
                artist: cleanText(metadata && metadata.artist),
                album: cleanText(metadata && metadata.album),
                isPlaying,
            };
        } catch (error) {
            return empty;
        }
    }

    function readAudioTiming() {
        let best = null;
        for (const element of deepQueryAll("audio,video")) {
            const duration = positiveNumber(element.duration);
            const position = positiveNumber(element.currentTime);
            if (duration === null || duration <= 0 || position === null) {
                continue;
            }
            const candidate = {
                position: Math.min(position, duration),
                duration,
                remaining: Math.max(0, duration - position),
                isPlaying: element.paused === true ? false : true,
            };
            if (!best) {
                best = candidate;
                continue;
            }
            // Prefer the element that is actually playing, then the longest.
            if (candidate.isPlaying !== best.isPlaying) {
                if (candidate.isPlaying) {
                    best = candidate;
                }
                continue;
            }
            if (candidate.duration > best.duration) {
                best = candidate;
            }
        }
        return best;
    }

    function readSliderTiming(scope) {
        for (const slider of deepQueryAll(
            'input[type="range"],[role="slider"],[aria-valuemax]',
            scope || document
        )) {
            if (!isVisible(slider)) {
                continue;
            }
            const hint = (
                (typeof slider.className === "string" ? slider.className : "") +
                " " +
                (slider.getAttribute("aria-label") || "") +
                " " +
                (slider.getAttribute("data-testid") || "")
            ).toLowerCase();
            if (/volume|mute|rating|zoom/.test(hint)) {
                continue;
            }
            const now = positiveNumber(
                slider.getAttribute("aria-valuenow") !== null
                    ? slider.getAttribute("aria-valuenow")
                    : slider.value
            );
            const max = positiveNumber(
                slider.getAttribute("aria-valuemax") !== null
                    ? slider.getAttribute("aria-valuemax")
                    : slider.max
            );
            if (now !== null && max !== null && max > 30 && now <= max + 1) {
                return {
                    position: now,
                    duration: max,
                    remaining: Math.max(0, max - now),
                };
            }
        }
        return null;
    }

    function readDomTiming(root) {
        let position = null;
        let duration = null;
        let remaining = null;

        const sliderTiming = readSliderTiming(root);
        if (sliderTiming) {
            return sliderTiming;
        }

        const unclassified = [];
        for (const element of deepQueryAll(TIME_SELECTORS.join(","), root)) {
            if (!isVisible(element)) {
                continue;
            }
            const text = cleanText(element.innerText || element.textContent);
            if (!text || text.length > 40 || !/\d{1,2}:\d{2}/.test(text)) {
                continue;
            }
            const times = [];
            const timeRegex = /(\d{1,2}:\d{2}(?::\d{2})?)/g;
            let match;
            while ((match = timeRegex.exec(text)) !== null) {
                const seconds = parseClock(match[1]);
                if (seconds !== null) {
                    times.push(seconds);
                }
            }
            if (times.length === 0) {
                continue;
            }
            const remainingMatch = text.match(
                /[-–—]\s*(\d{1,2}:\d{2}(?::\d{2})?)/
            );
            const hint = (
                (typeof element.className === "string" ? element.className : "") +
                " " +
                (element.getAttribute("data-testid") || "") +
                " " +
                (element.getAttribute("aria-label") || "")
            ).toLowerCase();

            if (remainingMatch) {
                const value = parseClock(remainingMatch[1]);
                if (value !== null) {
                    remaining = value;
                }
            }
            if (/duration|total|length/.test(hint)) {
                duration = Math.max(duration || 0, times[times.length - 1]);
            } else if (/remaining|left/.test(hint)) {
                remaining = Math.max(remaining || 0, times[times.length - 1]);
            } else if (/elapsed|current|position|progress/.test(hint)) {
                position = times[0];
            } else {
                for (const value of times) {
                    unclassified.push(value);
                }
            }
            if (times.length >= 2 && !remainingMatch) {
                if (position === null) {
                    position = times[0];
                }
                if (duration === null) {
                    duration = times[1];
                }
            }
        }

        if (position === null && unclassified.length > 0) {
            position = unclassified[0];
        }
        if (remaining === null && unclassified.length > 1) {
            const candidate = unclassified[1];
            if (candidate < unclassified[0]) {
                remaining = candidate;
            } else if (duration === null) {
                duration = candidate;
            }
        }
        if (position !== null && duration !== null) {
            position = Math.min(position, duration);
        }
        if (remaining === null && duration !== null && position !== null) {
            remaining = Math.max(0, duration - position);
        }
        if (duration === null && position !== null && remaining !== null) {
            duration = position + remaining;
        }
        return { position, duration, remaining };
    }

    function readDomState() {
        const session = readMediaSession();
        const root = findPlayerRoot();
        const scope = root || document;

        let title = root ? firstVisibleText(root, TITLE_SELECTORS) : "";
        let artist = root ? firstVisibleText(root, ARTIST_SELECTORS) : "";
        if (!title || JUNK_TITLES.test(title)) {
            title = session.title;
        }
        if (!artist) {
            artist = session.artist;
        }
        const cleaned = sanitizeTitleArtist(title, artist);
        title = cleaned.title;
        artist = cleaned.artist;
        if (!title) {
            return null;
        }

        const audio = readAudioTiming();
        const timing = readDomTiming(scope);
        let position =
            timing.position !== null ? timing.position : null;
        let duration =
            timing.duration !== null ? timing.duration : null;
        let remaining =
            timing.remaining !== null ? timing.remaining : null;

        if (audio) {
            if (audioTrackTitle !== title) {
                audioTrackTitle = title;
                audioTrackOffset = audio.position;
            }
            if (position === null) {
                const offset = audioTrackOffset === null ? 0 : audioTrackOffset;
                position = Math.max(0, audio.position - offset);
            }
        }
        if (duration === null && audio && timing.duration === null) {
            // The MusicKit audio element often spans the whole queue, so its
            // duration is only a last resort.
            duration = audio.duration;
        }
        if (remaining === null && duration !== null && position !== null) {
            remaining = Math.max(0, duration - position);
        }

        let isPlaying = session.isPlaying;
        if (isPlaying === null && audio) {
            isPlaying = audio.isPlaying;
        }
        if (isPlaying === null && root) {
            isPlaying = readDomPlaybackFlag(root);
        }

        const next = readPlayingNextCached(title, artist);
        return {
            source: timing.duration !== null ? "dom" : (audio ? "audio" : "dom"),
            title,
            artist,
            album: session.album || "",
            position,
            duration,
            remaining,
            is_playing: isPlaying,
            next_title: next.title || "",
            next_artist: next.artist || "",
        };
    }

    // ---------------------------------------------------------------------
    // Transport: WebSocket first, GM_xmlhttpRequest fallback
    // ---------------------------------------------------------------------
    function setPlaybackRate(rate, preservePitch) {
        let value = Number(rate);
        if (!Number.isFinite(value) || value <= 0) value = 1;
        value = Math.max(0.75, Math.min(1.5, value));
        const preserve = preservePitch !== false;
        // Browser media element tempo, pitch-preserving when supported.
        for (const element of deepQueryAll("audio,video")) {
            try { element.playbackRate = value; } catch (_e) {}
            try { element.preservesPitch = preserve; } catch (_e) {}
            try { element.webkitPreservesPitch = preserve; } catch (_e) {}
        }
        // MusicKit tempo hooks when available.
        if (musicKit) {
            try { musicKit.playbackRate = value; } catch (_e) {}
            try { if (musicKit.player) musicKit.player.playbackRate = value; } catch (_e) {}
        }
    }

    function _searchItems(result, type) {
        const bucket = result?.[type] || result?.results?.[type];
        if (Array.isArray(bucket)) return bucket;
        if (Array.isArray(bucket?.data)) return bucket.data;
        return [];
    }

    async function _queueMusicSongs(musicKit, songs) {
        if (!musicKit?.search || !musicKit?.setQueue) return;
        let started = false;
        const list = Array.isArray(songs) ? songs.slice(0, 30) : [];
        for (const s of list) {
            const query = String(
                s.query || [s.artist, s.title].filter(Boolean).join(" ") || s.title || ""
            ).trim().slice(0, 200);
            if (!query) continue;
            let result;
            try { result = await musicKit.search(query, { types: ["songs"], limit: 3 }); }
            catch (_e) { continue; }
            const hit = _searchItems(result, "songs")[0];
            if (!hit?.id) continue;
            if (!started) {
                await musicKit.setQueue({ song: hit.id });
                if (musicKit.play) await musicKit.play();
                started = true;
            } else if (typeof musicKit.appendToQueue === "function") {
                await musicKit.appendToQueue({ song: hit.id });
            } else if (musicKit.queue && typeof musicKit.queue.append === "function") {
                await musicKit.queue.append({ song: hit.id });
            } else if (typeof musicKit.playNext === "function") {
                // Last resort: insert next; honest degradation, still a real track.
                await musicKit.playNext({ song: hit.id });
            } else {
                // No append API: leave first track playing; report nothing invented.
            }
        }
    }

    async function _searchAndPlay(musicKit, query, preferredTypes) {
        const searchQuery = String(query || "").trim().slice(0, 200);
        if (!searchQuery || !musicKit?.search || !musicKit?.setQueue) return;
        let result;
        try { result = await musicKit.search(searchQuery, { types: preferredTypes, limit: 10 }); }
        catch (_e) { return; }
        let selected = null;
        let selectedType = "";
        for (const type of preferredTypes) {
            const hit = _searchItems(result, type)[0];
            if (hit?.id) { selected = hit; selectedType = type; break; }
        }
        if (!selected?.id) return;
        const queueKey = { songs: "song", playlists: "playlist", stations: "station" }[selectedType] || "song";
        await musicKit.setQueue({ [queueKey]: selected.id });
        if (musicKit.play) await musicKit.play();
    }

    function handleServerMessage(raw) {
        let msg;
        try { msg = JSON.parse(String(raw)); } catch (_e) { return; }
        if (!msg || typeof msg !== "object") return;
        if (msg.type === "play_mix" || msg.type === "on_today_mix") {
            const appleTracks = Array.isArray(msg.tracks)
                ? msg.tracks
                : (Array.isArray(msg.apple_tracks) ? msg.apple_tracks : []);
            void _queueMusicSongs(musicKit, appleTracks).catch(() => {});
            return;
        }
        if (msg.type === "set_tempo" || msg.type === "set_speed") {
            setPlaybackRate(msg.rate ?? msg.speed ?? msg.tempo_rate, msg.preserve_pitch ?? msg.preserves_pitch);
            return;
        }
        if (msg.type !== "search_play" && msg.type !== "queue_mix") return;
        const musicKit = findMusicKitInstance();
        if (!musicKit) return;
        const query = String(msg.query || msg.vibe || msg.song || msg.mood || "").trim();
        const searchQuery = msg.type === "queue_mix" && query && !/\bmix\b/i.test(query)
            ? `${query} mix`
            : query;
        const preferred = msg.type === "queue_mix"
            ? ["playlists", "stations", "songs"]
            : ["songs", "stations", "playlists"];
        void _searchAndPlay(musicKit, searchQuery, preferred).catch(() => {});
    }



    function getHttpRequest() {
        try {
            if (typeof GM_xmlhttpRequest === "function") {
                return GM_xmlhttpRequest;
            }
            if (
                typeof GM !== "undefined" &&
                GM &&
                typeof GM.xmlHttpRequest === "function"
            ) {
                return GM.xmlHttpRequest.bind(GM);
            }
        } catch (_error) {
            return null;
        }
        return null;
    }

    function logHttpFailure(message) {
        const now = Date.now();
        if (now - httpFailureLoggedAt >= HTTP_ERROR_LOG_MS) {
            httpFailureLoggedAt = now;
            console.debug(`${LOG_PREFIX} HTTP fallback: ${message}`);
        }
    }

    function sendViaHttp(text) {
        const request = getHttpRequest();
        if (!request) {
            return false;
        }
        if (httpInFlight) {
            pendingHttpPayload = text;
            return true;
        }
        httpInFlight = true;
        if (!httpFallbackLogged) {
            httpFallbackLogged = true;
            console.info(
                `${LOG_PREFIX} WebSocket unavailable; using HTTP fallback ${HTTP_URL}`
            );
        }

        const finish = () => {
            httpInFlight = false;
            const pending = pendingHttpPayload;
            pendingHttpPayload = null;
            if (pending) {
                sendViaHttp(pending);
            }
        };

        try {
            request({
                method: "POST",
                url: HTTP_URL,
                headers: { "Content-Type": "application/json" },
                data: text,
                timeout: 5000,
                onload: (response) => {
                    if (response.status < 200 || response.status >= 300) {
                        logHttpFailure(`server returned HTTP ${response.status}`);
                    }
                    finish();
                },
                onerror: () => {
                    logHttpFailure("request failed");
                    finish();
                },
                ontimeout: () => {
                    logHttpFailure("request timed out");
                    finish();
                },
                onabort: finish,
            });
        } catch (error) {
            logHttpFailure(String(error));
            finish();
            return false;
        }
        return true;
    }

    function sendPayload(text) {
        if (socket && socket.readyState === WebSocket.OPEN) {
            try {
                socket.send(text);
                return true;
            } catch (error) {
                console.debug(`${LOG_PREFIX} WebSocket send failed:`, error);
            }
        }
        return sendViaHttp(text);
    }

    function scheduleReconnect() {
        if (reconnectTimer !== null) {
            return;
        }
        const delay = reconnectDelay;
        reconnectDelay = Math.min(reconnectDelay * 2, RECONNECT_MAX_MS);
        reconnectTimer = window.setTimeout(() => {
            reconnectTimer = null;
            connectWebSocket();
        }, delay);
    }

    function connectWebSocket() {
        if (
            socket &&
            (socket.readyState === WebSocket.OPEN ||
                socket.readyState === WebSocket.CONNECTING)
        ) {
            return;
        }
        try {
            socket = new WebSocket(WS_URL);
        } catch (error) {
            console.debug(`${LOG_PREFIX} WebSocket creation failed:`, error);
            scheduleReconnect();
            return;
        }

        socket.addEventListener("message", (event) => {
            try { handleServerMessage(event.data); } catch (_e) {}
        });
        socket.addEventListener("open", () => {
            reconnectDelay = RECONNECT_MIN_MS;
            httpFallbackLogged = false;
            console.info(`${LOG_PREFIX} WebSocket connected to ${WS_URL}`);
            emitPlaybackState(true);
        });
        socket.addEventListener("error", () => {
            try {
                socket.close();
            } catch (_error) {
                // onclose schedules reconnection.
            }
        });
        socket.addEventListener("close", () => {
            socket = null;
            scheduleReconnect();
        });
    }

    // ---------------------------------------------------------------------
    // State emission
    // ---------------------------------------------------------------------

    function emitPlaybackState(force) {
        pollMusicKit();
        let state = readMusicKitState();
        if (!state) {
            state = readDomState();
        } else if (
            state.duration === null ||
            state.position === null ||
            state.is_playing === null
        ) {
            const dom = readDomState();
            if (dom) {
                if (state.duration === null) {
                    state.duration = dom.duration;
                }
                if (state.position === null) {
                    state.position = dom.position;
                }
                if (state.remaining === null) {
                    state.remaining = dom.remaining;
                }
                if (state.is_playing === null) {
                    state.is_playing = dom.is_playing;
                }
                if (!state.artist) {
                    state.artist = dom.artist;
                }
                if (!state.next_title) {
                    state.next_title = dom.next_title;
                    state.next_artist = dom.next_artist;
                }
            }
        }
        if (!state || !state.title) {
            const now = Date.now();
            if (now - lastDiagAt >= 10000) {
                lastDiagAt = now;
                const session = readMediaSession();
                console.info(
                    `${LOG_PREFIX} no playback state yet (MusicKit=${
                        musicKit ? "yes" : "no"
                    }, mediaSession=${session.title ? "yes" : "no"}, playerBar=${
                        findPlayerRoot() ? "yes" : "no"
                    }, slider=${readSliderTiming(document) ? "yes" : "no"})`
                );
            }
            return;
        }

        const signature = [
            state.title,
            state.artist,
            state.is_playing,
            state.next_title,
            state.next_artist,
        ].join("|");
        const signatureChanged = signature !== lastSentSignature;
        const now = Date.now();
        const pausedHeartbeatDue = now - lastSentAt >= PAUSED_HEARTBEAT_MS;
        if (
            !force &&
            !signatureChanged &&
            state.is_playing !== true &&
            !pausedHeartbeatDue
        ) {
            return;
        }

        const payload = JSON.stringify({
            type: "playback_state",
            source: state.source,
            title: state.title,
            artist: state.artist || "",
            album: state.album || "",
            position: state.position,
            duration: state.duration,
            remaining: state.remaining,
            is_playing: state.is_playing,
            next_title: state.next_title || "",
            next_artist: state.next_artist || "",
        });

        if (sendPayload(payload)) {
            lastSentAt = now;
            lastSentSignature = signature;
            if (signatureChanged) {
                console.info(
                    `${LOG_PREFIX} state [${state.source}]: ${state.title} — ${state.artist} ` +
                        `(${state.position ?? "?"}/${state.duration ?? "?"}, ` +
                        `playing=${state.is_playing})`
                );
            }
        }
    }

    function startObservers() {
        const observer = new MutationObserver(() => {
            if (musicKit) {
                return;
            }
            window.clearTimeout(startObservers.domTimer);
            startObservers.domTimer = window.setTimeout(
                () => emitPlaybackState(false),
                350
            );
        });
        try {
            observer.observe(document.documentElement, {
                childList: true,
                subtree: true,
                characterData: true,
                attributes: true,
                attributeFilter: [
                    "class",
                    "aria-label",
                    "aria-current",
                    "data-testid",
                ],
            });
        } catch (error) {
            console.debug(`${LOG_PREFIX} MutationObserver unavailable:`, error);
        }

        document.addEventListener("visibilitychange", () => {
            if (!document.hidden) {
                emitPlaybackState(true);
            }
        });
        window.addEventListener("focus", () => emitPlaybackState(true));
    }

    console.info(`${LOG_PREFIX} playback bridge v2.6.0 loaded`);
    connectWebSocket();
    pollMusicKit();
    window.setInterval(pollMusicKit, MUSICKIT_POLL_MS);
    window.setInterval(() => emitPlaybackState(false), STATE_TICK_MS);
    startObservers();
})();
