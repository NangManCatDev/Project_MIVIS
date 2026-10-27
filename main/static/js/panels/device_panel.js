/**
 * MIVIS — 기기 패널: 배터리 · 화면 밝기 · 시스템 음량 · Wi-Fi · 블루투스 · 전원.
 *
 * 덱에는 MIVIS 만 있어 OS 설정을 열 수 없다 — 그래서 여기서 바꾼다. 실제 일은 Electron 메인의
 * device_control.js 가 한다(화면이 도는 기계의 것). 이 기기에 없거나 MIVIS 가 바꿀 수 없는 것은
 * 그렇다고 말한다(윈도우의 블루투스 연결 등) — 되는 척하지 않는다.
 *
 * 빅픽처 빠른 메뉴와 설정 → 기기가 같은 패널을 그린다: MivisDevice.mount(container).
 * 사람이 누르는 것이다. AI 도구가 아니다(전원은 확인 상자를 거친 것만 — device_control 도 confirm 을 본다).
 */
'use strict';

(function () {
    var mounts = [];
    var st = null, loading = false, lastAt = 0;
    var again = false, inflight = null;           // 조회 중에 들어온 강제 갱신 — 끝나면 한 번 더
    var scan = { wifi: null, bt: null, wifiBusy: false, btBusy: false };
    var pwFor = '';                               // 비밀번호를 묻는 중인 SSID
    var pwVal = '';                               // 쓰던 비밀번호 — 다시 그려도 남게
    var subs = [];

    function api() { return (window.pywebview && window.pywebview.api) || null; }
    function el(tag, cls, text) {
        var e = document.createElement(tag);
        if (cls) e.className = cls;
        if (text != null) e.textContent = text;
        return e;
    }
    function svg(d) {
        return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + d + '</svg>';
    }
    var IC = {
        bat: svg('<rect x="2" y="7" width="17" height="10" rx="2"/><path d="M22 11v2"/>'),
        sun: svg('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'),
        vol: svg('<path d="M11 5 6 9H2v6h4l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/>'),
        wifi: svg('<path d="M2 8.8a15 15 0 0 1 20 0"/><path d="M5 12.5a10 10 0 0 1 14 0"/><path d="M8.5 16a5 5 0 0 1 7 0"/><circle cx="12" cy="19.5" r="1"/>'),
        lock: svg('<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>'),
        bt: svg('<path d="m7 7 10 10-5 5V2l5 5L7 17"/>'),
        power: svg('<path d="M12 3v9"/><path d="M6.3 6.3a8 8 0 1 0 11.4 0"/>')
    };

    function call(m, args) {
        var a = api();
        if (!a || typeof a[m] !== 'function') return Promise.resolve({ ok: false, error: '이 화면에서는 기기를 다룰 수 없습니다' });
        return Promise.resolve(a[m].apply(a, args || [])).catch(function (e) { return { ok: false, error: String(e) }; });
    }
    function toast(text, kind) { if (window.MivisToast) window.MivisToast(text, kind); }
    function cmd(action, args, okText) {
        return call('device_command', [action, args || {}]).then(function (r) {
            if (r && r.ok) { if (r.warning) toast(r.warning, 'warn'); else if (okText) toast(okText); }
            else toast('하지 못했습니다 — ' + ((r && r.error) || '알 수 없는 이유'), 'err');
            return r;
        });
    }

    // ════════════════════ 상태 ════════════════════
    function refresh(force) {
        // 조회 중에 온 강제 갱신(명령 직후)은 버리지 않고 끝난 뒤 한 번 더 — 버리면 먼저 시작한 조회의 옛 상태가
        // 그려져 음소거 단추가 반대로 보이고, 다시 누르면 같은 값을 또 보내 '안 눌리는' 단추가 됐다(감사).
        if (loading) { if (force) again = true; return inflight || Promise.resolve(st); }
        if (!force && st && Date.now() - lastAt < 4000) { renderAll(); return Promise.resolve(st); }
        loading = true;
        renderAll();
        inflight = call('device_status').then(function (r) {
            loading = false;
            st = r;
            lastAt = Date.now();
            renderAll();
            subs.forEach(function (f) { try { f(st); } catch (e) { /* noop */ } });
            if (again) { again = false; return refresh(true); }
            return st;
        });
        return inflight;
    }

    // ════════════════════ 그리기 ════════════════════
    function cap(box, text, icon) {
        var c = el('div', 'dv-cap');
        if (icon) c.innerHTML = icon;                                     // 정적 SVG
        c.appendChild(document.createTextNode(text));
        box.appendChild(c);
    }
    function hint(box, text) { box.appendChild(el('p', 'dv-hint', text)); }
    function btn(text, cls, fn, title) {
        var b = el('button', 'dv-b' + (cls ? ' ' + cls : ''), text);
        b.type = 'button';
        if (title) b.title = title;
        b.addEventListener('click', fn);
        return b;
    }
    function slider(label, value, onDone) {
        var w = el('div', 'dv-sl');
        var lb = el('div', 'dv-lb');
        lb.appendChild(el('span', null, label));
        var v = el('span', 'dv-v', value + '%');
        lb.appendChild(v);
        w.appendChild(lb);
        var r = el('input');
        r.type = 'range'; r.min = '0'; r.max = '100'; r.step = '1'; r.value = String(value);
        r.setAttribute('aria-label', label);
        r.addEventListener('input', function () { v.textContent = r.value + '%'; });
        // 놓을 때 한 번만 보낸다 — 끄는 동안 매번 보내면 PowerShell 이 줄을 선다.
        r.addEventListener('change', function () { onDone(Number(r.value)); });
        w.appendChild(r);
        return w;
    }
    function barsFor(sig) { return sig == null ? '' : sig >= 75 ? '●●●●' : sig >= 50 ? '●●●○' : sig >= 25 ? '●●○○' : '●○○○'; }

    function render(box) {
        box.textContent = '';
        if (!st) {
            hint(box, loading ? '기기 상태를 읽는 중…' : '아직 읽지 않았습니다');
            return;
        }
        if (!st.ok) {
            hint(box, '기기 상태를 읽지 못했습니다 — ' + (st.error || ''));
            box.appendChild(btn('다시 읽기', '', function () { refresh(true); }));
            return;
        }

        // ── 배터리 ──
        if (st.battery && st.battery.present) {
            cap(box, '배터리', IC.bat);
            var b = st.battery, row = el('div', 'dv-bat');
            var meter = el('div', 'dv-meter');
            var fill = el('i');
            fill.style.width = Math.max(0, Math.min(100, b.percent || 0)) + '%';
            if ((b.percent || 0) <= 15 && !b.charging) meter.classList.add('low');
            meter.appendChild(fill);
            row.appendChild(meter);
            var t = (b.percent != null ? b.percent + '%' : '—') + (b.charging ? ' · 충전 중' : '');
            if (!b.charging && b.minutes) t += ' · 약 ' + (b.minutes >= 60 ? Math.floor(b.minutes / 60) + '시간 ' : '') + (b.minutes % 60) + '분 남음';
            row.appendChild(el('span', null, t));
            box.appendChild(row);
        }

        // ── 밝기 ──
        cap(box, '화면 밝기', IC.sun);
        if (st.brightness && st.brightness.supported) {
            box.appendChild(slider('밝기', st.brightness.percent, function (v) {
                cmd('brightness', { value: v }).then(function () { refresh(true); });
            }));
        } else hint(box, (st.brightness && st.brightness.reason) || '바꿀 수 없습니다');

        // ── 시스템 음량 ──
        cap(box, '시스템 음량', IC.vol);
        if (st.volume && st.volume.supported) {
            box.appendChild(slider('전체 출력', st.volume.percent, function (v) {
                cmd('volume', { value: v }).then(function () { refresh(true); });
            }));
            var mute = btn(st.volume.muted ? '음소거 풀기' : '음소거', st.volume.muted ? 'on' : '', function () {
                cmd('mute', { on: !st.volume.muted }).then(function () { refresh(true); });
            });
            mute.setAttribute('aria-pressed', String(!!st.volume.muted));
            box.appendChild(el('div', 'dv-row')).appendChild(mute);
        } else hint(box, (st.volume && st.volume.reason) || '바꿀 수 없습니다');

        // ── Wi-Fi ──
        cap(box, 'Wi-Fi', IC.wifi);
        var w = st.wifi || {};
        if (!w.supported) hint(box, w.reason || '이 기기에는 Wi-Fi 가 없습니다');
        else {
            var line = el('div', 'dv-line');
            line.textContent = w.enabled === false ? '꺼져 있음'
                             : w.connected ? '연결됨 · ' + w.ssid + (w.signal != null ? ' · 신호 ' + w.signal + '%' : '')
                             : '연결 안 됨';
            line.classList.toggle('ok', !!w.connected);
            box.appendChild(line);
            var acts = el('div', 'dv-row');
            if (w.enabled !== false) {
                acts.appendChild(btn(scan.wifiBusy ? '찾는 중…' : '주변 찾기', '', wifiScan));
                if (w.connected) acts.appendChild(btn('연결 끊기', '', function () {
                    cmd('wifi_disconnect', {}, '연결을 끊었습니다').then(function () { refresh(true); });
                }));
            }
            // 라벨에 대상을 붙인다 — 같은 패널에 '끄기'가 셋(Wi-Fi·블루투스·전원)이면 잘못 누른다.
            if (w.canToggle) acts.appendChild(btn(w.enabled === false ? 'Wi-Fi 켜기' : 'Wi-Fi 끄기', '', function () {
                cmd('wifi_radio', { on: w.enabled === false }).then(function () { scan.wifi = null; refresh(true); });
            }));
            box.appendChild(acts);
            if (scan.wifi) box.appendChild(wifiList(w));
        }

        // ── 블루투스 ──
        cap(box, '블루투스', IC.bt);
        var bt = st.bluetooth || {};
        if (!bt.supported) hint(box, bt.reason || '이 기기에는 블루투스가 없습니다');
        else {
            if (bt.canControl) {
                var bl = el('div', 'dv-row');
                bl.appendChild(el('span', 'dv-line' + (bt.powered ? ' ok' : ''), bt.powered ? '켜짐' : '꺼짐'));
                bl.appendChild(btn(bt.powered ? '블루투스 끄기' : '블루투스 켜기', '', function () {
                    cmd('bt_power', { on: !bt.powered }).then(function () { refresh(true); });
                }));
                if (bt.powered) bl.appendChild(btn(scan.btBusy ? '찾는 중…(8초)' : '새 기기 찾기', '', btScan));
                box.appendChild(bl);
            }
            var list = el('div', 'dv-list');
            (bt.devices || []).forEach(function (d) {
                var r = el('div', 'dv-item');
                r.appendChild(el('span', 'nm', d.name));
                if (bt.canControl) {
                    r.appendChild(el('span', 'st' + (d.connected ? ' ok' : ''), d.connected ? '연결됨' : '연결 안 됨'));
                    r.appendChild(btn(d.connected ? '끊기' : '연결', '', function () {
                        cmd(d.connected ? 'bt_disconnect' : 'bt_connect', { id: d.id }, d.connected ? '연결을 끊었습니다' : '연결했습니다')
                            .then(function () { refresh(true); });
                    }));
                }
                list.appendChild(r);
            });
            if (!(bt.devices || []).length) list.appendChild(el('div', 'dv-hint', '페어링된 기기가 없습니다'));
            box.appendChild(list);
            if (!bt.canControl && bt.reason) hint(box, bt.reason);
            if (scan.bt && scan.bt.length) {
                box.appendChild(el('div', 'dv-sub', '주변의 새 기기'));
                var nl = el('div', 'dv-list');
                scan.bt.forEach(function (d) {
                    var r = el('div', 'dv-item');
                    r.appendChild(el('span', 'nm', d.name));
                    r.appendChild(btn('페어링', '', function () {
                        toast("'" + d.name + "' 페어링 중…");
                        cmd('bt_pair', { id: d.id }, '페어링했습니다').then(function () { scan.bt = null; refresh(true); });
                    }));
                    nl.appendChild(r);
                });
                box.appendChild(nl);
            } else if (scan.bt) hint(box, '새 기기를 찾지 못했습니다 — 기기를 페어링 모드로 두고 다시 찾아 보세요');
        }

        // ── 전원 ──
        cap(box, '전원', IC.power);
        var pw = el('div', 'dv-row dv-power');
        pw.appendChild(btn('절전', '', function () { power('sleep'); }));
        pw.appendChild(btn('다시 시작', 'warn', function () { power('restart'); }));
        pw.appendChild(btn('전원 끄기', 'danger', function () { power('shutdown'); }));
        box.appendChild(pw);
    }

    function wifiList(w) {
        var list = el('div', 'dv-list');
        if (!scan.wifi.length) { list.appendChild(el('div', 'dv-hint', '주변에 보이는 네트워크가 없습니다')); return list; }
        scan.wifi.forEach(function (n) {
            var cur = w.connected && n.ssid === w.ssid;
            var r = el('div', 'dv-item' + (cur ? ' cur' : ''));
            var nm = el('span', 'nm', n.ssid);
            if (n.secure) { var lk = el('i', 'lk'); lk.innerHTML = IC.lock; nm.appendChild(lk); }
            r.appendChild(nm);
            r.appendChild(el('span', 'st', barsFor(n.signal)));
            if (!cur) r.appendChild(btn('연결', '', function () {
                if (n.secure) {
                    var panel = r.closest('.dv-panel');      // renderAll 이 r 을 떼어 내기 전에
                    pwFor = n.ssid; pwVal = ''; renderAll(); focusPw(panel);
                }
                else wifiConnect(n.ssid, '');
            }));
            list.appendChild(r);
            if (pwFor === n.ssid) list.appendChild(pwRow(n.ssid));
        });
        return list;
    }
    function pwRow(ssid) {
        var row = el('div', 'dv-pw');
        var i = el('input', 'dv-in');
        i.type = 'password';
        i.placeholder = "'" + ssid + "' 비밀번호";
        i.autocomplete = 'off';
        i.setAttribute('aria-label', ssid + ' 비밀번호');
        i.value = pwVal;
        i.addEventListener('input', function () { pwVal = i.value; });
        i.addEventListener('keydown', function (e) {
            if (e.isComposing || e.keyCode === 229) return;           // 한글 조합 중 Enter/Esc 는 가로채지 않는다
            if (e.key === 'Enter') { e.preventDefault(); wifiConnect(ssid, i.value); }
            else if (e.key === 'Escape') { e.preventDefault(); pwFor = ''; pwVal = ''; renderAll(); }
        });
        row.appendChild(i);
        row.appendChild(btn('연결', 'ok', function () { wifiConnect(ssid, i.value); }));
        row.appendChild(btn('취소', '', function () { pwFor = ''; pwVal = ''; renderAll(); }));
        return row;
    }
    // 그 패널의 칸에 — 빅픽처·설정 두 곳에 붙어 있으면 문서 첫 칸(숨은 쪽일 수 있다)에 가던 것.
    function focusPw(panel) {
        setTimeout(function () {
            var scope = (panel && panel.isConnected) ? panel : document;
            var i = scope.querySelector('.dv-pw .dv-in');
            if (i) i.focus();
        }, 30);
    }

    function wifiScan() {
        if (scan.wifiBusy) return;
        scan.wifiBusy = true;
        renderAll();
        call('device_command', ['wifi_scan', {}]).then(function (r) {
            scan.wifiBusy = false;
            if (r && r.ok) scan.wifi = r.networks || [];
            else toast('주변 네트워크를 찾지 못했습니다 — ' + ((r && r.error) || ''), 'err');
            renderAll();
        });
    }
    function wifiConnect(ssid, password) {
        toast("'" + ssid + "' 에 연결하는 중…");
        pwFor = ''; pwVal = '';                       // 비밀번호를 화면 상태에 남겨 두지 않는다
        renderAll();
        cmd('wifi_connect', { ssid: ssid, password: password || '' }, "'" + ssid + "' 에 연결했습니다")
            .then(function () { setTimeout(function () { refresh(true); }, 1500); });
    }
    function btScan() {
        if (scan.btBusy) return;
        scan.btBusy = true;
        renderAll();
        call('device_command', ['bt_scan', {}]).then(function (r) {
            scan.btBusy = false;
            if (r && r.ok) scan.bt = r.devices || [];
            else toast('주변 기기를 찾지 못했습니다 — ' + ((r && r.error) || ''), 'err');
            renderAll();
        });
    }

    var POWER = {
        sleep: { title: '절전할까요?', text: '화면과 소리가 꺼집니다. 전원 단추를 누르면 깨어납니다.', ok: '절전', danger: false },
        restart: { title: '기기를 다시 시작할까요?', text: 'MIVIS 와 열린 탭이 모두 닫힙니다. 저장하지 않은 편집은 사라집니다.', ok: '다시 시작', danger: true },
        shutdown: { title: '기기를 끌까요?', text: 'MIVIS 와 열린 탭이 모두 닫힙니다. 저장하지 않은 편집은 사라집니다.', ok: '끄기', danger: true }
    };
    function power(action) {
        var p = POWER[action];
        var ask = window.MivisConfirm ? window.MivisConfirm(p.title, p.text, p.ok, p.danger)
                                      : Promise.resolve(window.confirm(p.title + '\n' + p.text));
        ask.then(function (ok) {
            if (!ok) return;
            cmd('power', { action: action, confirm: true });       // 확인을 거친 것만 — device_control 도 confirm 을 본다
        });
    }

    function renderAll() {
        mounts = mounts.filter(function (m) { return m.isConnected; });
        // 비밀번호를 치던 중이면 다시 그린 뒤 그 칸으로 돌려놓는다 — 검색이 끝나며 칸째 새로 만들어 값·포커스가 사라졌다.
        var ae = document.activeElement;
        var typingIn = (ae && ae.closest && ae.closest('.dv-pw')) ? ae.closest('.dv-panel') : null;
        mounts.forEach(render);
        if (typingIn) {
            var i = typingIn.querySelector('.dv-pw .dv-in');
            if (i) { i.focus(); try { i.setSelectionRange(i.value.length, i.value.length); } catch (e) { /* noop */ } }
        }
    }

    window.MivisDevice = {
        /** 패널을 그 자리에 그린다. 같은 상태를 여러 자리가 나눠 쓴다. */
        mount: function (box) {
            if (!box) return;
            box.classList.add('dv-panel');
            if (mounts.indexOf(box) < 0) mounts.push(box);
            render(box);
            refresh(false);
        },
        refresh: function () { return refresh(true); },
        state: function () { return st; },
        onChange: function (fn) { if (typeof fn === 'function') subs.push(fn); }
    };

    // 설정 → 기기: 처음 펼칠 때 그린다(settings_tab.js 가 펼침을 맡고, 여기는 그리기만).
    document.addEventListener('DOMContentLoaded', function () {
        var head = document.querySelector('.settings-acc-head[data-acc="acc-device"]');
        if (!head) return;
        head.addEventListener('click', function () {
            setTimeout(function () {
                if (head.getAttribute('aria-expanded') === 'true') window.MivisDevice.mount(document.getElementById('set-device-panel'));
            }, 0);
        });
    });
})();
