/**
 * MIVIS — 오디오 패널 화면 (§3.12 FR-AUD)
 *
 * 데이터는 다른 파일들이 만든다. 이 파일은 **그리기만** 한다:
 *
 *     ytmusic.js       곡 · 아티스트 · 진행 · 재생상태 · 조작        → Now Playing 카드
 *     audio_sources.js 웹뷰 볼륨 · 음소거 · RMS · 덕킹 · 마스터      → 마스터 슬라이더
 *     audio_chime.js   알림음 합성 · 실측 레벨 · 볼륨 · 음소거       → '알림음' 줄
 *     panels.js        Python 이 밀어 주는 TTS RMS                   → '음성 출력' 줄
 *
 * ── 지어내지 않는 자리 (P-2) ──
 * 목업에는 있었지만 이 앱에 대응하는 것이 없으면 그리지 않는다. 반대로 '알림음' 은
 * 줄을 그리기 위해 소리를 **실제로 만들었다**(audio_chime.js) — 화면만 채우지 않는다.
 * 진행바·시간은 <video> 에서 읽은 실제 값이고, 못 읽으면 '—' 로 두고 사유를 쓴다.
 *
 * ── 왜 JS 가 마크업을 만드나 ──
 * 아이콘이 라인아트 SVG 로 통일돼 있고(NFR-VIS-03) 재생/일시정지처럼 상태에 따라 바뀌는
 * 것이 있다. 경로를 index.html 에 흩어 두면 바꿀 때마다 여러 곳을 고쳐야 해서 여기 모은다.
 */
'use strict';

(function () {

    function $(id) { return document.getElementById(id); }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }

    // ── 라인아트 아이콘 (stroke 1.7 · 24 그리드 — apps.js / shell.js 와 같은 계열) ──
    var I = {
        vol:   '<path d="M11 5 6.5 9H3v6h3.5L11 19z"/><path d="M15 9.5a3.5 3.5 0 0 1 0 5"/><path d="M17.5 7a7 7 0 0 1 0 10"/>',
        volLow:'<path d="M11 5 6.5 9H3v6h3.5L11 19z"/><path d="M15 9.5a3.5 3.5 0 0 1 0 5"/>',
        mute:  '<path d="M11 5 6.5 9H3v6h3.5L11 19z"/><path d="m16 10 5 5M21 10l-5 5"/>',
        prev:  '<path d="M18 5v14l-9-7z"/><path d="M6 5v14"/>',
        next:  '<path d="M6 5v14l9-7z"/><path d="M18 5v14"/>',
        play:  '<path d="M8 5v14l11-7z"/>',
        pause: '<path d="M9 5v14M15 5v14"/>',
        repeat:'<path d="m17 2 3 3-3 3"/><path d="M20 5H8a4 4 0 0 0-4 4v1"/><path d="m7 22-3-3 3-3"/><path d="M4 19h12a4 4 0 0 0 4-4v-1"/>',
        note:  '<circle cx="9" cy="17" r="3"/><path d="M12 17V4l8-2v13"/><circle cx="17" cy="15" r="3"/>',
        mic:   '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
        bell:  '<path d="M18 8a6 6 0 1 0-12 0c0 6-2 7-2 7h16s-2-1-2-7"/><path d="M10.5 20a2 2 0 0 0 3 0"/>',
        globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a15 15 0 0 1 0 18 15 15 0 0 1 0-18Z"/>'
    };
    function svg(key, cls) {
        var s = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
              + 'stroke-linecap="round" stroke-linejoin="round">' + (I[key] || '') + '</svg>';
        var d = el('span', cls || 'aico');
        d.innerHTML = s;                     // 신뢰된 정적 경로(위 상수)
        return d;
    }
    function setIcon(node, key) {
        node.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
                       + 'stroke-linecap="round" stroke-linejoin="round">' + (I[key] || '') + '</svg>';
    }

    function mmss(sec) {
        sec = Math.max(0, Math.floor(Number(sec) || 0));
        var m = Math.floor(sec / 60), s = sec % 60;
        return m + ':' + (s < 10 ? '0' : '') + s;
    }

    // ════════════════════ 1. 마스터 볼륨 ════════════════════

    var masterSl = null, masterVal = null, masterIco = null, masterDragging = false;

    function buildMaster() {
        var row = $('audio-master-row');
        if (!row) return;
        row.textContent = '';

        masterIco = svg('vol', 'aico amaster-i');
        var sl = document.createElement('input');
        sl.type = 'range'; sl.min = '0'; sl.max = '100'; sl.step = '1';
        sl.className = 'vsl';
        sl.id = 'audio-master';
        sl.setAttribute('aria-label', '마스터 볼륨 (모든 웹 소리)');
        masterVal = el('span', 'vpct mono');

        var init = window.MivisAudio ? Math.round(window.MivisAudio.master() * 100) : 100;
        sl.value = String(init);
        masterVal.textContent = String(init);

        sl.addEventListener('pointerdown', function () { masterDragging = true; });
        var end = function () {
            masterDragging = false;
            if (window.MivisAudio) window.MivisAudio.setMaster(sl.value / 100, true);
        };
        sl.addEventListener('pointerup', end);
        sl.addEventListener('pointercancel', end);
        sl.addEventListener('change', end);          // 키보드 조작도 확정 처리
        sl.addEventListener('input', function () {
            masterVal.textContent = sl.value;
            paintMasterIcon(sl.value);
            if (window.MivisAudio) window.MivisAudio.setMaster(sl.value / 100, false);
        });

        row.appendChild(masterIco);
        row.appendChild(sl);
        row.appendChild(masterVal);
        masterSl = sl;
        paintMasterIcon(init);
    }

    function paintMasterIcon(v) {
        if (!masterIco) return;
        v = Number(v) || 0;
        setIcon(masterIco, v <= 0 ? 'mute' : (v < 50 ? 'volLow' : 'vol'));
    }

    // ════════════════════ 2. Now Playing (YouTube Music) ════════════════════

    var np = {};                 // 만들어 둔 노드들
    var seekDragging = false;

    function buildNowPlaying() {
        var box = $('nowp');
        if (!box) return;
        box.textContent = '';

        // ── 윗줄: 앨범아트 · 곡/아티스트 · 레벨 점 ──
        var top = el('div', 'nowp-top');

        var art = el('div', 'nowp-art');
        art.appendChild(svg('note', 'aico'));       // 아트가 오기 전 자리지기
        var artImg = document.createElement('img');
        artImg.alt = '';
        artImg.className = 'nowp-art-img';
        artImg.hidden = true;
        artImg.addEventListener('error', function () { artImg.hidden = true; });
        art.appendChild(artImg);

        var meta = el('div', 'nowp-meta');
        var title = el('div', 'nowp-t', '—');
        var artist = el('div', 'nowp-a', '준비 중');
        meta.appendChild(title); meta.appendChild(artist);

        // 레벨 점 4개 — audio_sources.js 가 웹뷰 안에서 잰 실제 RMS 로 움직인다.
        var viz = el('div', 'nowp-viz');
        viz.setAttribute('aria-hidden', 'true');
        var dots = [];
        for (var i = 0; i < 4; i++) { var d = document.createElement('i'); viz.appendChild(d); dots.push(d); }

        top.appendChild(art); top.appendChild(meta); top.appendChild(viz);

        // ── 시간 · 진행바 ──
        var times = el('div', 'nowp-times mono');
        var cur = el('span', null, '0:00'), dur = el('span', null, '0:00');
        times.appendChild(cur); times.appendChild(dur);

        var seek = document.createElement('input');
        seek.type = 'range'; seek.min = '0'; seek.max = '1000'; seek.step = '1'; seek.value = '0';
        seek.className = 'seek';
        seek.setAttribute('aria-label', '재생 위치');
        var seekFrom = null;                 // 누른 순간의 값 — 실제로 움직였는지 본다
        seek.addEventListener('pointerdown', function () {
            seekDragging = true;
            seekFrom = seek.value;
        });
        var seekDragEndAt = 0;
        var seekEnd = function () {
            if (!seekDragging) return;
            seekDragging = false;
            seekDragEndAt = Date.now();
            // 값이 그대로면 탐색하지 않는다. 슬라이더를 스치기만 했는데 재생 위치가
            // 움직이면 "갑자기 이동" 으로 보인다.
            if (seek.value === seekFrom) return;
            var s = window.MivisYTM && window.MivisYTM.state();
            // 조건은 '길이를 아는가' 하나다 — MivisYTM.seek 와 같은 기준이어야 한다.
            // 여기에 settling 을 더 걸었더니, 폴링이 잠깐 밀린 것만으로 조작이 통째로
            // 무시되고 손잡이가 옛 자리로 돌아갔다(길이는 멀쩡히 알고 있는데도).
            if (s && s.dur > 0 && window.MivisYTM) {
                window.MivisYTM.seek(s.dur * (seek.value / 1000));
            }
        };
        seek.addEventListener('pointerup', seekEnd);
        seek.addEventListener('pointercancel', seekEnd);
        // 키보드(←→)로 옮긴 것은 끌기가 아니라 바로 change 다 — 끌기 중일 때만 보던 동안 시간 표시만 잠깐 바뀌고
        // 위치는 그대로였다(감사). 끌기가 아니면 곧바로 탐색한다.
        seek.addEventListener('change', function () {
            if (seekDragging) { seekEnd(); return; }
            if (Date.now() - seekDragEndAt < 400) return;       // 방금 끌기로 이미 탐색했다
            var s = window.MivisYTM && window.MivisYTM.state();
            if (s && s.dur > 0 && window.MivisYTM) window.MivisYTM.seek(s.dur * (seek.value / 1000));
        });
        // 슬라이더 밖에서 손을 떼면 pointerup 이 안 올 수 있다. 그대로 두면 seekDragging 이
        // 참으로 굳어 진행바가 영영 갱신되지 않는다(멈춘 것처럼 보인다).
        window.addEventListener('pointerup', function () {
            if (seekDragging) seekEnd();
        }, true);
        seek.addEventListener('input', function () {
            // 드래그 중에는 폴링이 값을 덮지 않는다(아래 paint 참고) — 표시만 따라간다.
            var s = window.MivisYTM && window.MivisYTM.state();
            if (s && s.dur > 0) cur.textContent = mmss(s.dur * (seek.value / 1000));
        });

        // ── 트랜스포트 ──
        var tp = el('div', 'tport');
        function tb(key, label, fn, cls) {
            var b = document.createElement('button');
            b.type = 'button';
            b.className = 'tpb' + (cls ? ' ' + cls : '');
            b.title = label;
            b.setAttribute('aria-label', label);
            setIcon(b, key);
            b.addEventListener('click', function () {
                if (!window.MivisYTM) return;
                try { fn(); } catch (e) { /* noop */ }
            });
            return b;
        }
        var bPrev = tb('prev', '이전 곡', function () { window.MivisYTM.prev(); });
        var bPlay = tb('play', '재생', function () { window.MivisYTM.toggle(); }, 'tpb-main');
        var bNext = tb('next', '다음 곡', function () { window.MivisYTM.next(); });
        var bRep  = tb('repeat', '반복', function () { window.MivisYTM.repeat(); });
        var bMute = tb('vol', '음소거', function () { window.MivisYTM.mute(); });
        tp.appendChild(bPrev); tp.appendChild(bPlay); tp.appendChild(bNext);
        tp.appendChild(bRep); tp.appendChild(bMute);

        box.appendChild(top); box.appendChild(times); box.appendChild(seek); box.appendChild(tp);

        // 카드를 누르면 YTM 탭이 열린다(검색해서 다른 곡을 고르려면 결국 그 화면이 필요하다).
        top.addEventListener('click', function () {
            if (window.openYtMusic) window.openYtMusic();
        });
        top.title = 'YouTube Music 열기';

        np = { box: box, art: art, artImg: artImg, title: title, artist: artist, dots: dots,
               cur: cur, dur: dur, seek: seek, play: bPlay, mute: bMute, rep: bRep };
    }

    function paintNowPlaying(s) {
        if (!np.box) return;
        var up = !!(s && s.up);
        var ok = !!(s && s.ok && !s.loading && s.title);

        np.box.dataset.state = !up ? 'off' : (ok ? (s.paused ? 'paused' : 'playing') : 'loading');

        if (!up) {
            np.title.textContent = 'YouTube Music';
            np.artist.textContent = '준비 중…';
        } else if (!ok) {
            np.title.textContent = 'YouTube Music';
            np.artist.textContent = s.artist === '연결 실패' ? '연결 실패 — 탭에서 확인' : '불러오는 중…';
        } else {
            if (np.title.textContent !== s.title) {
                np.title.textContent = s.title;
                np.title.title = s.title;
            }
            if (np.artist.textContent !== s.artist) {
                np.artist.textContent = s.artist || '';
                np.artist.title = s.artist || '';
            }
        }

        // 앨범아트 — 있으면 쓰고, 없으면 음표 자리지기가 그대로 보인다.
        if (ok && s.art) {
            if (np.artImg.getAttribute('src') !== s.art) np.artImg.setAttribute('src', s.art);
            np.artImg.hidden = false;
        } else {
            np.artImg.hidden = true;
        }

        // 시간·진행은 따로 그린다 — 폴링(0.5초) 사이에도 이어서 움직여야 하기 때문이다.
        npState = s;
        npAt = Date.now();
        paintProgress();

        setIcon(np.play, (ok && !s.paused) ? 'pause' : 'play');
        np.play.title = (ok && !s.paused) ? '일시정지' : '재생';
        np.play.setAttribute('aria-label', np.play.title);

        setIcon(np.mute, s && s.muted ? 'mute' : 'vol');
        np.mute.classList.toggle('on', !!(s && s.muted));

        // 반복 상태는 YTM 이 aria-label 로 알려 준다('반복 사용 안 함' 등). 문구는 로케일마다
        // 달라 문자열을 해석하지 않고, 꺼짐이 아니면 켜진 것으로만 표시한다.
        var rep = (s && s.repeatMode) || '';
        np.rep.classList.toggle('on', !!rep && !/off|안 함|없음/i.test(rep));
        if (rep) np.rep.title = rep;
    }

    var npState = null, npAt = 0, lastShown = -1;

    /** 시간·진행바.
     *
     *  ytmusic.js 는 0.5초마다 묻는다. 그 값만 쓰면 손잡이가 0.5초씩 뚝뚝 끊겨 움직인다 —
     *  그래서 **마지막 값 이후 흐른 시간을 더해** 이어 그린다. 재생 중일 때만 더한다
     *  (멈춰 있는데 흘러가면 그게 더 이상하다).
     *
     *  길이를 아직 모르면(곡 전환 중) '—' 로 둔다. 틀린 위치를 보여 주느니 그게 정직하다.
     *  드래그 중에는 손 밑에서 값을 바꾸지 않는다. */
    function paintProgress() {
        if (!np.box) return;
        var s = npState;
        var dur = (s && s.dur > 0) ? s.dur : 0;

        if (np.dur.textContent !== (dur ? mmss(dur) : '—')) {
            np.dur.textContent = dur ? mmss(dur) : '—';
        }
        np.seek.disabled = !dur;

        if (seekDragging) return;
        if (!dur) {
            if (np.cur.textContent !== '—') np.cur.textContent = '—';
            if (np.seek.value !== '0') np.seek.value = '0';
            return;
        }

        var cur = s.cur;
        if (!s.paused) cur += (Date.now() - npAt) / 1000;
        cur = Math.max(0, Math.min(cur, dur));

        // YTM 표시는 1초 단위다. 거기에 경과를 더하다 보면 새 값이 도착할 때 아주 조금
        // 뒤로 물러난다(실측: 슬라이더 값이 25→27→25 로 톱니). 재생 중에는 앞으로만 가게
        // 다듬는다. 크게 뒤로 가는 것(탐색·곡 전환)은 진짜이므로 그대로 따른다.
        if (!s.paused && lastShown >= 0 && cur < lastShown && (lastShown - cur) < 1.5) {
            cur = lastShown;
        }
        lastShown = cur;

        var t = mmss(cur);
        if (np.cur.textContent !== t) np.cur.textContent = t;
        var pos = String(Math.round((cur / dur) * 1000));
        if (np.seek.value !== pos) np.seek.value = pos;
    }

    /** 레벨 점 — 음악 소스의 실제 RMS. 소리가 없으면 전부 내려앉는다. */
    function paintViz() {
        if (!np.dots) return;
        var lv = 0, playing = false;
        if (window.MivisAudio) {
            var m = window.MivisAudio.sources('music')[0];
            if (m) { lv = m.anOk ? (m.level || 0) : 0; playing = m.audible && !m.muted; }
        }
        // RMS 는 음악에서 대개 0.05~0.25 다 — 제곱근으로 눌러야 눈에 보이게 움직인다.
        var v = Math.min(1, Math.sqrt(lv) * 2.2);
        for (var i = 0; i < np.dots.length; i++) {
            // 점마다 문턱을 달리 둬 왼쪽부터 차오르게 한다.
            var need = (i + 1) / (np.dots.length + 1);
            var on = playing && v >= need * 0.75;
            var h = on ? (5 + Math.min(9, v * 12)) : 5;
            np.dots[i].style.height = h.toFixed(1) + 'px';
            np.dots[i].classList.toggle('on', on);
        }
    }

    // ════════════════════ 3. 믹서 (음성 출력 · 알림음) ════════════════════

    function mixRow(id, iconKey, tone, name) {
        var wrap = el('div', 'mrow');
        wrap.id = id;
        wrap.style.setProperty('--tone', 'var(--' + tone + ')');

        var ico = el('div', 'mrow-i');
        ico.appendChild(svg(iconKey, 'aico'));

        var meta = el('div', 'mrow-meta');
        var n = el('div', 'mrow-n', name);
        var s = el('div', 'mrow-s', '대기');
        meta.appendChild(n); meta.appendChild(s);

        var meter = el('div', 'mrow-m');
        meter.setAttribute('aria-hidden', 'true');
        var bar = document.createElement('i');
        meter.appendChild(bar);

        var mb = document.createElement('button');
        mb.type = 'button';
        mb.className = 'mrow-mute';
        setIcon(mb, 'vol');

        wrap.appendChild(ico); wrap.appendChild(meta); wrap.appendChild(meter); wrap.appendChild(mb);
        return { wrap: wrap, state: s, bar: bar, mute: mb };
    }

    var rowTts = null, rowChime = null;

    function buildMixer() {
        var box = $('audio-mix');
        if (!box) return;
        box.textContent = '';

        // ── 음성 출력 (JARVIS) ──
        // 레벨은 Python(voice.py)이 밀어 주는 실측 RMS 다. panels.js 의 mivisAudioLevel 이
        // #src-tts / #src-tts-state / #src-tts-bar 를 직접 만지므로 그 id 를 그대로 준다.
        rowTts = mixRow('src-tts', 'mic', 'ai', 'JARVIS 음성');
        rowTts.state.id = 'src-tts-state';
        rowTts.bar.id = 'src-tts-bar';
        // 음소거 버튼을 두지 않는다 — TTS 는 Python 프로세스가 winsound 로 내보내서
        // 렌더러가 끌 수 없다. 끄는 시늉만 하는 버튼은 거짓말이다(P-2).
        rowTts.mute.remove();
        box.appendChild(rowTts.wrap);

        // ── 알림음 ──
        rowChime = mixRow('src-chime', 'bell', 'butter', '알림음');
        rowChime.mute.addEventListener('click', function (ev) {
            ev.stopPropagation();
            if (!window.MivisChime) return;
            var m = window.MivisChime.setMuted();
            setIcon(rowChime.mute, m ? 'mute' : 'vol');
            rowChime.mute.classList.toggle('on', m);
            paintChime();
        });
        // 줄을 누르면 한 번 들려준다 — 볼륨을 정하려면 들어 봐야 한다.
        rowChime.wrap.addEventListener('click', function () {
            if (window.MivisChime) window.MivisChime.test();
        });
        rowChime.wrap.title = '눌러서 소리 확인';
        box.appendChild(rowChime.wrap);

        if (window.MivisChime && window.MivisChime.muted()) {
            setIcon(rowChime.mute, 'mute');
            rowChime.mute.classList.add('on');
        }
    }

    function paintChime() {
        if (!rowChime || !window.MivisChime) return;
        var lv = window.MivisChime.level();
        var muted = window.MivisChime.muted();
        var on = lv > 0.01;
        rowChime.wrap.classList.toggle('on', on);
        rowChime.state.textContent = muted ? '음소거' : (on ? '울리는 중' : '대기');
        rowChime.bar.style.transform = 'scaleX(' + Math.min(1, lv * 2.2).toFixed(3) + ')';
    }

    // ════════════════════ 4. 장치 (스피커 · 48 kHz) ════════════════════
    //
    // 표본율은 AudioContext 가 알려 주는 **실제 출력 표본율**이다. 장치 이름은
    // enumerateDevices 로 얻는데, 권한이 없으면 label 이 빈 문자열로 온다 —
    // 그때는 이름을 지어내지 않고 '스피커' 라고만 쓴다.

    function paintDevice() {
        var box = $('audio-dev');
        if (!box) return;
        var sr = (window.MivisChime && window.MivisChime.sampleRate()) || 0;
        var khz = sr ? (Math.round(sr / 100) / 10) + ' kHz' : '';

        function put(name) {
            box.textContent = khz ? (name + ' · ' + khz) : name;
        }
        put('스피커');

        if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return;
        navigator.mediaDevices.enumerateDevices().then(function (list) {
            var out = list.filter(function (d) { return d.kind === 'audiooutput'; });
            var def = null;
            for (var i = 0; i < out.length; i++) {
                if (out[i].deviceId === 'default' && out[i].label) { def = out[i]; break; }
            }
            if (!def) { for (var j = 0; j < out.length; j++) { if (out[j].label) { def = out[j]; break; } } }
            if (!def || !def.label) return;                 // 권한 없음 — '스피커' 그대로 둔다
            // "기본값 - 스피커 (Realtek(R) Audio)" 같은 긴 이름을 줄인다.
            var nm = def.label.replace(/^기본값\s*-\s*/, '').replace(/^Default\s*-\s*/i, '');
            nm = nm.replace(/\s*\([^)]*\)\s*$/, '').trim() || '스피커';
            if (nm.length > 22) nm = nm.slice(0, 21) + '…';
            put(nm);
            box.title = def.label + (khz ? ' · ' + khz : '');
        }).catch(function () { /* 권한 거부 — '스피커' 그대로 */ });
    }

    // ════════════════════ 루프 ════════════════════
    //
    // 레벨 두 가지(음악 RMS · 알림음 RMS)만 빠르게 돌린다. 곡 정보·진행은 ytmusic.js 가
    // 밀어 주므로 여기서 폴링하지 않는다.

    var VIZ_MS = 120;

    function start() {
        buildMaster();
        buildNowPlaying();
        buildMixer();
        paintDevice();

        if (window.MivisYTM) window.MivisYTM.onUpdate(paintNowPlaying);
        else paintNowPlaying(null);

        setInterval(function () { paintViz(); paintChime(); paintProgress(); }, VIZ_MS);

        // 마스터 슬라이더는 다른 곳에서 바뀌지 않지만, 저장값이 늦게 읽히는 경우를 대비해
        // 한 번 더 맞춘다(localStorage 접근이 막힌 환경에서도 안전하게).
        setTimeout(function () {
            if (!masterSl || masterDragging || !window.MivisAudio) return;
            var v = String(Math.round(window.MivisAudio.master() * 100));
            if (masterSl.value !== v) { masterSl.value = v; masterVal.textContent = v; paintMasterIcon(v); }
        }, 800);
    }

    document.addEventListener('DOMContentLoaded', start);
})();
