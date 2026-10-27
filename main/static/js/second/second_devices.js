/**
 * MIVIS 세컨드 스크린 — 기기 목록 · 상세 · 유형별 컨트롤 (§3.1 ~ §3.3)
 *
 * 요구사항 대응
 *   FR-DEV-01  연결 상태별 그룹 분리 + 개수
 *   FR-DEV-02  상태 부제 — 값이 있으면 실측값, 없으면 사유
 *   FR-DEV-03  전원 토글. 행 클릭(상세 진입)과 스위치 클릭을 분리
 *   FR-DEV-04  끊긴 기기 조작 거부 + 캐릭터가 사유 설명
 *   FR-DEV-05  기기 추가(페어링 진입)
 *   FR-DEV-06  선택 상태 aria-current + 상세 뷰 동기화
 *   FR-DEV-07  유형별 아이콘 틴트
 *   FR-DTL-01~07  상세·컨트롤·기기정보·기기로그·뷰전환·단일 액션·3중 피드백
 *
 * ── 데이터 소스 (어댑터 seam) ──
 * 기기 목록/명령은 window.mivisSecond.deviceList() / deviceCommand() 로 백엔드에
 * 요청한다. 백엔드에 장치 어댑터가 없으면({ok:false}) **데모 4종**으로 폴백하고
 * 상단에 그 사실을 표시한다. 설계서 §1.3 비목표 — 프로토콜 스택은 구현하지 않는다.
 */
'use strict';

window.JS2 = window.JS2 || {};

(function () {
    var bridge = function () { return window.mivisSecond || null; };

    var SENSOR_HISTORY = 60;      // 센서 추이 그래프에 보관할 표본 수

    var devices = [];
    var curId = null;
    var demoMode = false;
    var refreshTimer = 0;

    // ── DOM 헬퍼 (문자열 결합 대신 노드 — 기기명이 외부 입력이라) ──────────────
    function h(tag, attrs, kids) {
        var e = document.createElement(tag);
        if (attrs) Object.keys(attrs).forEach(function (k) {
            var v = attrs[k];
            if (v == null || v === false) return;
            if (k === 'class') e.className = v;
            else if (k === 'text') e.textContent = v;
            else if (k === 'html') e.innerHTML = v;           // 내부 상수 SVG 만
            else if (k.slice(0, 2) === 'on') e.addEventListener(k.slice(2), v);
            else e.setAttribute(k, v === true ? '' : v);
        });
        (kids || []).forEach(function (c) { if (c) e.appendChild(c); });
        return e;
    }
    function svg(path, size) {
        return h('span', {
            class: 'ico', 'aria-hidden': 'true',
            html: '<svg width="' + (size || 20) + '" height="' + (size || 20) + '" viewBox="0 0 24 24"'
                + ' fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"'
                + ' stroke-linejoin="round">' + path + '</svg>'
        });
    }
    function $(id) { return document.getElementById(id); }

    // ── 아이콘 (NFR-ICN-01/02 라인아트 24 그리드, 이모지 금지) ────────────────
    var ICON = {
        cam:    '<rect x="3" y="6" width="18" height="13" rx="2"/><circle cx="12" cy="12.5" r="3.2"/><path d="M8 6l1.5-2h5L16 6"/>',
        light:  '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M19.1 4.9L17 7M7 17l-2.1 2.1"/>',
        fan:    '<circle cx="12" cy="12" r="2.4"/><path d="M12 9.6V3a4 4 0 0 1 3.4 6.1M14.4 12H21a4 4 0 0 1-5.9 3.5M12 14.4V21a4 4 0 0 1-3.4-6.1M9.6 12H3a4 4 0 0 1 5.9-3.5"/>',
        sensor: '<path d="M10 13.5V5a2 2 0 1 1 4 0v8.5a4.5 4.5 0 1 1-4 0Z"/><path d="M12 17.5v-4"/>',
        other:  '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M9 9h6v6H9z"/>'
    };
    var TINT = {
        cam:    { tint: 'rgba(var(--rose-rgb), var(--a-soft))',  tone: 'var(--rose)'  },
        light:  { tint: 'rgba(var(--butter-rgb), var(--a-soft))', tone: 'var(--butter)' },
        fan:    { tint: 'rgba(var(--sky-rgb), var(--a-soft))',   tone: 'var(--sky)'   },
        sensor: { tint: 'rgba(var(--mint-rgb), var(--a-soft))',  tone: 'var(--mint)'  },
        other:  { tint: 'var(--s2)',                             tone: 'var(--tx2)'   }
    };

    var CV = [
        ['손', 'hand',   '<path d="M9 11V6a2 2 0 1 1 4 0v5M13 11V4a2 2 0 1 1 4 0v9M5 13v-1a2 2 0 1 1 4 0v1M17 13a5 5 0 0 1-5 8h-2a6 6 0 0 1-5-3l-2-4"/>'],
        ['얼굴', 'face',  '<circle cx="12" cy="12" r="9"/><path d="M8 14s1.5 2 4 2 4-2 4-2M9 9h.01M15 9h.01"/>'],
        ['자세', 'pose',  '<circle cx="12" cy="4" r="2"/><path d="M12 6v7M12 13l-4 6M12 13l4 6M6 9l6 1 6-1"/>'],
        ['Live2D', 'live2d', '<rect x="3" y="4" width="18" height="14" rx="2"/><path d="M8 20h8M12 18v2"/>'],
        ['VRM', 'vrm',    '<path d="M12 2 3 7v10l9 5 9-5V7z"/><path d="M3 7l9 5 9-5"/>']
    ];

    // ── 데모 폴백 (백엔드 어댑터 없음) ────────────────────────────────────────
    function demoDevices() {
        var now = Date.now();
        return [
            { id: 'light-living', name: '거실 조명', type: 'light', online: true, power: true,
              state: { brightness: 72, kelvin: 5000, preset: 'day' },
              info: { protocol: 'Matter over Wi-Fi', watt: 8.4, latencyMs: 12, fw: 'v2.4.1' },
              lastSeen: now },
            { id: 'fan-desk', name: '서큘레이터', type: 'fan', online: true, power: true,
              state: { speed: 2, swing: true, timerMin: null },
              info: { protocol: 'Zigbee 3.0', watt: 21.6, latencyMs: 30, fw: 'v1.8.0' },
              lastSeen: now },
            { id: 'cam-door', name: '현관 카메라', type: 'cam', online: false, power: false,
              state: { running: false, pipelines: { face: true, vrm: true }, backend: 'auto', width: 1920, height: 1080, fps: 30 },
              info: { protocol: 'RTSP', watt: null, latencyMs: null, fw: 'v3.0.2' },
              lastSeen: now - 12 * 60000 },
            { id: 'sensor-room', name: '온습도 센서', type: 'sensor', online: false, power: false,
              state: { tempC: null, humidity: null, battery: 13 },
              info: { protocol: 'Zigbee 3.0', watt: null, latencyMs: null, fw: 'v1.2.0' },
              lastSeen: now - 12 * 60000 }
        ];
    }

    // ── 부제 (FR-DEV-02) ─────────────────────────────────────────────────────
    function ago(ts) {
        if (!ts) return '수신 기록 없음';
        var m = Math.floor((Date.now() - ts) / 60000);
        if (m < 1) return '방금 전 마지막 수신';
        if (m < 60) return m + '분 전 마지막 수신';
        var hr = Math.floor(m / 60);
        return hr < 24 ? hr + '시간 전 마지막 수신' : Math.floor(hr / 24) + '일 전 마지막 수신';
    }

    function subtitle(d) {
        if (!d.online) {
            // 사유 + 마지막 수신 (값이 없을 때는 사유를 쓴다)
            var why = d.state && d.state.battery != null && d.state.battery < 20
                ? '배터리 ' + d.state.battery + '%' : '응답 없음';
            return why + ' · ' + ago(d.lastSeen);
        }
        var s = d.state || {};
        if (d.type === 'light') {
            if (!d.power) return '꺼짐';
            var kv = s.kelvin != null ? (s.kelvin >= 5000 ? '주광색' : s.kelvin >= 3500 ? '주백색' : '전구색') : null;
            return ['밝기 ' + (s.brightness != null ? s.brightness + '%' : '—'), kv].filter(Boolean).join(' · ');
        }
        if (d.type === 'fan') {
            if (!d.power) return '꺼짐';
            return (s.speed ? s.speed + '단' : '—') + ' · 회전 ' + (s.swing ? '켜짐' : '꺼짐');
        }
        if (d.type === 'cam') {
            if (!s.running) return '연결됨 · 캡처 정지';
            var act = Object.keys(s.pipelines || {}).filter(function (k) { return s.pipelines[k]; }).length;
            return s.width + '×' + s.height + ' · ' + s.fps + ' fps · 파이프라인 ' + act + '종';
        }
        if (d.type === 'sensor') {
            var t = s.tempC != null ? s.tempC.toFixed(1) + '℃' : '온도 —';
            var hu = s.humidity != null ? s.humidity + '%' : '습도 —';
            return t + ' · ' + hu;
        }
        return d.power ? '켜짐' : '꺼짐';
    }

    // ── 목록 렌더 (§3.1) ─────────────────────────────────────────────────────
    function renderList() {
        var box = $('dev-list');
        if (!box) return;
        box.textContent = '';

        var on = devices.filter(function (d) { return d.online; });
        var off = devices.filter(function (d) { return !d.online; });

        var cnt = $('dev-count');
        if (cnt) cnt.textContent = devices.length ? (devices.length + '대 중 ' + on.length + '대') : '0대';

        if (!devices.length) {
            box.appendChild(h('div', { class: 'empty' }, [
                h('b', { text: '등록된 기기가 없음' }),
                document.createTextNode('아래에서 기기를 추가하면 목록에 표시됨')
            ]));
            box.appendChild(addButton());
            return;
        }

        // FR-DEV-01 그룹 헤더 + 개수
        function group(title, list) {
            if (!list.length) return;
            box.appendChild(h('div', { class: 'dgrp' }, [
                document.createTextNode(title), h('i'), h('b', { text: String(list.length) })
            ]));
            list.forEach(function (d) { box.appendChild(deviceRow(d)); });
        }
        group('연결됨', on);
        group('끊김', off);
        box.appendChild(addButton());

        if (demoMode) {
            box.appendChild(h('div', { class: 'empty-inline', style: 'margin-top:8px' },
                [document.createTextNode('백엔드 장치 어댑터 없음 — 데모 기기를 표시 중')]));
        }
    }

    function addButton() {
        // FR-DEV-05
        return h('button', {
            class: 'addr', type: 'button', text: '+ 기기 추가',
            onclick: openPairing
        });
    }

    // ── FR-DEV-05 페어링 (§3.1) ──────────────────────────────────────────────
    // 어댑터의 second_device_pair_scan / _add 를 호출한다. 어댑터가 없으면 왜 못 하는지와
    // 다음 행동을 함께 보여준다(NFR-CMN-05 빈 상태 규칙).
    function openPairing() {
        var body = h('div', { class: 'pairbody' });
        var rescan = h('button', { class: 'fchip', type: 'button', text: '다시 검색', hidden: true });

        var dlg = h('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': '기기 추가' }, [
            h('div', { class: 'modal-box' }, [
                h('div', { class: 'modal-hd' }, [
                    h('span', { text: '기기 추가' }),
                    rescan,
                    h('button', {
                        class: 'fchip', type: 'button', text: '닫기',
                        onclick: function () { close(); }
                    })
                ]),
                body
            ])
        ]);

        function close() {
            document.removeEventListener('keydown', onKey);
            if (dlg.parentNode) dlg.parentNode.removeChild(dlg);
        }
        function onKey(e) { if (e.key === 'Escape') { e.preventDefault(); close(); } }
        document.addEventListener('keydown', onKey);
        dlg.addEventListener('click', function (e) { if (e.target === dlg) close(); });

        function scan() {
            rescan.hidden = true;
            body.textContent = '';
            body.appendChild(h('div', { class: 'empty' }, [
                h('b', { text: '주변 기기 검색 중' }),
                document.createTextNode('잠시만 기다려 주세요')
            ]));

            var b = bridge();
            var p = (b && typeof b.pairScan === 'function')
                ? b.pairScan().catch(function () { return { ok: false, reason: 'bridge' }; })
                : Promise.resolve({ ok: false, reason: 'no_adapter' });

            p.then(function (r) {
                body.textContent = '';
                rescan.hidden = false;

                if (!r || !r.ok) {
                    // 사유 + 다음 행동 (NFR-CMN-05)
                    body.appendChild(h('div', { class: 'empty' }, [
                        h('b', { text: '검색할 수 없음' }),
                        document.createTextNode('장치 어댑터가 연결돼 있지 않음'),
                        h('br'),
                        document.createTextNode('백엔드에 second_device_pair_scan 어댑터가 등록되면 여기서 검색됨')
                    ]));
                    JS2.log.add('WARN', '기기 검색 실패 — 장치 어댑터 없음', null, null);
                    return;
                }

                var found = r.found || [];
                if (!found.length) {
                    body.appendChild(h('div', { class: 'empty' }, [
                        h('b', { text: '검색된 기기가 없음' }),
                        document.createTextNode('기기를 페어링 모드로 두고 다시 검색해 보세요')
                    ]));
                    JS2.log.add('INFO', '기기 검색 완료 — 0대', null, null);
                    return;
                }

                JS2.log.add('OK', '기기 검색 완료 — ' + found.length + '대', null, null);
                found.forEach(function (f) {
                    var tint = TINT[f.type] || TINT.other;
                    body.appendChild(h('div', {
                        class: 'dev', role: 'button', tabindex: '0',
                        style: '--tint:' + tint.tint + ';--tone:' + tint.tone,
                        onclick: function () { add(f); }
                    }, [
                        h('span', { class: 'ic', html: '<svg width="20" height="20" viewBox="0 0 24 24"'
                            + ' fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"'
                            + ' stroke-linejoin="round">' + (ICON[f.type] || ICON.other) + '</svg>' }),
                        h('span', { class: 'txt' }, [
                            h('span', { class: 'nm', text: f.name || f.id }),
                            h('span', { class: 'st2', text: f.hint || '등록하려면 선택' })
                        ]),
                        h('span', { class: 'fchip', text: '등록' })
                    ]));
                });
            });
        }

        function add(f) {
            var b = bridge();
            if (!(b && typeof b.pairAdd === 'function')) return;
            b.pairAdd(f.id).then(function (r) {
                if (r && r.ok && r.device) {
                    JS2.log.add('OK', '기기 등록 완료', r.device.id, r.device.name || f.name);
                    JS2.shell.say((f.name || '새 기기') + ' 등록했음.');
                    close();
                    load();
                } else {
                    JS2.log.add('ERROR', '기기 등록 실패 — ' + ((r && r.reason) || '알 수 없음'), null, f.name || null);
                    JS2.shell.say((f.name || '그 기기') + ' 등록 실패했음.');
                }
            });
        }

        rescan.addEventListener('click', scan);
        document.body.appendChild(dlg);
        scan();
    }

    function deviceRow(d) {
        var tint = TINT[d.type] || TINT.other;
        var row = h('div', {
            class: 'dev' + (d.power ? ' on' : '') + (d.online ? '' : ' offline'),
            role: 'button', tabindex: '0',
            'aria-current': String(d.id === curId),
            style: '--tint:' + tint.tint + ';--tone:' + tint.tone
        }, [
            h('span', { class: 'ic', html: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none"'
                + ' stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'
                + (ICON[d.type] || ICON.other) + '</svg>' }),
            h('span', { class: 'txt' }, [
                h('span', { class: 'nm', text: d.name }),
                h('span', { class: 'st2', text: subtitle(d) })
            ]),
            h('button', {
                class: 'sw', type: 'button',
                'aria-label': d.name + ' 전원',
                'aria-pressed': String(!!d.power),
                onclick: function (ev) { ev.stopPropagation(); togglePower(d); }
            })
        ]);
        // FR-DEV-03 행 클릭 = 상세 진입 (스위치와 분리)
        row.addEventListener('click', function () { select(d.id); });
        row.addEventListener('keydown', function (ev) {
            if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select(d.id); }
        });
        return row;
    }

    // ── 조작 (FR-DTL-07: 캐릭터 + 전체 로그 + 기기 로그 3중 반영) ──────────────
    function feedback(d, level, message, speech) {
        JS2.log.add(level, message, d.id, d.name);       // 전체 로그 + (기기 로그는 같은 저장소)
        if (speech) JS2.shell.say(speech);               // 캐릭터 발화
        if (curId === d.id) renderDetail();              // 기기 로그 섹션 즉시 갱신
        JS2.shell.reportToMain({ deviceId: d.id, deviceName: d.name, level: level, message: message });
    }

    function command(d, action, payload) {
        var b = bridge();
        if (demoMode || !b || typeof b.deviceCommand !== 'function') return Promise.resolve({ ok: true, local: true });
        return b.deviceCommand(d.id, action, payload || {}).catch(function () { return { ok: false }; });
    }

    function togglePower(d) {
        // FR-DEV-04 끊긴 기기는 조작 거부 + 사유 설명
        if (!d.online) {
            JS2.shell.say(d.name + '은(는) 지금 응답이 없음. 전원부터 확인해줘.');
            JS2.log.add('WARN', '오프라인 기기 조작 거부 — 전원 토글', d.id, d.name);
            return;
        }
        var next = !d.power;
        d.power = next;
        if (d.type === 'cam' && !next) d.state.running = false;
        renderList();
        if (curId === d.id) renderDetail();
        command(d, 'power', { on: next }).then(function (r) {
            if (r && r.state) { d.state = r.state; renderList(); }
        });
        feedback(d, 'OK', '전원 ' + (next ? 'ON' : 'OFF'), d.name + ' ' + (next ? '켰음' : '껐음') + '.');
    }

    function select(id) {
        curId = id;
        renderList();
        JS2.shell.setView('dev');   // 헤더를 쓰려면 뷰 전환이 먼저다(renderDetail 이 뷰를 확인한다)
        renderDetail(true);          // 기기 전환은 사용자의 명시적 행동 — 보류 없이 즉시
    }

    // ── 상세 (§3.2 · §3.3) ───────────────────────────────────────────────────
    function current() {
        return devices.filter(function (d) { return d.id === curId; })[0] || null;
    }

    // 상세 뷰는 통째로 다시 그린다(구조가 유형마다 달라 부분 갱신이 더 위험하다).
    // 대신 **사용자 조작을 절대 파괴하지 않도록** 두 겹으로 막는다:
    //   1) interacting — 포인터를 누르고 있거나 상세 안에 포커스가 있으면 다시 그리지 않고
    //      보류했다가, 조작이 끝나면 그때 그린다. (안 막으면 어댑터가 상태를 밀 때마다
    //      드래그 중인 슬라이더가 원래 값으로 되돌아가고 포커스가 BODY 로 날아간다.)
    //   2) 시그니처 — 화면에 실제로 보이는 값이 그대로면 아예 다시 그리지 않는다.
    //      (15초 폴링이 아무 변화 없이 DOM 을 갈아엎던 것 방지)
    var interacting = false, pendingDetail = false, lastSig = null;

    // '값을 들고 있는' 컨트롤만 보호 대상이다. 버튼은 눌리는 즉시 값이 확정되므로 막을 필요가
    // 없고(막으면 클릭 후 화면이 안 바뀐다), 슬라이더·셀렉트는 조작 도중의 중간 상태가 있다.
    function isValueControl(el) {
        return !!el && /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName);
    }

    function detailSignature(d) {
        if (!d) return 'none';
        try {
            return JSON.stringify([d.id, d.name, d.online, d.power, d.state, d.info,
                                   ago(d.lastSeen), JS2.log.countFor(d.id),
                                   !!frames[d.id]]);
        } catch (e) { return String(Math.random()); }   // 순환 참조 등 — 그냥 다시 그린다
    }

    // 가드는 **시간 제한**이다. '포커스가 있는 동안' 잡으면, 사용자가 슬라이더에 포커스를 두고
    // 자리를 뜬 순간 상세 화면이 영원히 안 바뀐다(감시 화면에선 치명적). 그래서
    //   · 포인터를 누르고 있는 동안  · 마지막 값 변경 후 EDIT_IDLE_MS 이내
    // 에만 보류하고, 그 뒤엔 스스로 풀린다. 키보드 연속성은 data-ctl 포커스 복원이 담당한다.
    var EDIT_IDLE_MS = 1200;
    var pointerDown = false, lastEditAt = 0, idleTimer = 0;

    function armEditing() {
        interacting = true;
        lastEditAt = Date.now();
        clearTimeout(idleTimer);
        idleTimer = setTimeout(maybeEndEditing, EDIT_IDLE_MS);
    }

    function maybeEndEditing() {
        var quiet = Date.now() - lastEditAt >= EDIT_IDLE_MS;
        if (pointerDown || !quiet) {                 // 아직 조작 중 — 다시 확인
            idleTimer = setTimeout(maybeEndEditing, EDIT_IDLE_MS);
            return;
        }
        interacting = false;
        if (pendingDetail) { pendingDetail = false; renderDetail(); }
    }

    function wireInteractionGuard() {
        var el = $('view-dev');
        if (!el) return;
        el.addEventListener('pointerdown', function (e) {
            if (isValueControl(e.target)) { pointerDown = true; armEditing(); }
        });
        // 값이 실제로 움직이는 중 — 드래그든 방향키든 확실한 편집 신호다
        el.addEventListener('input', function (e) {
            if (isValueControl(e.target)) armEditing();
        });
        var release = function () {
            if (!pointerDown) return;
            pointerDown = false;
            armEditing();                             // 손을 뗀 시점부터 유예 시작
        };
        window.addEventListener('pointerup', release);
        window.addEventListener('pointercancel', release);
    }

    function renderDetail(force) {
        var el = $('view-dev');
        if (!el) return;
        var d = current();

        // 조작 중이면 미룬다 — 편집 중인 값과 포커스를 빼앗지 않는다
        if (interacting && !force) { pendingDetail = true; return; }

        var sig = detailSignature(d);
        if (!force && sig === lastSig && el.childNodes.length) return;
        lastSig = sig;

        // 다시 그리면 노드가 바뀌어 포커스가 BODY 로 떨어진다. 키보드만으로 조작하는 경로가
        // 끊기지 않도록 data-ctl 키로 같은 컨트롤에 포커스를 되돌린다(§8 키보드 도달성).
        var refocus = (el.contains(document.activeElement) && document.activeElement.getAttribute)
            ? document.activeElement.getAttribute('data-ctl') : null;

        el.textContent = '';

        // 헤더는 기기 뷰가 실제로 떠 있을 때만 건드린다. load() 가 비동기라
        // setView('log') 뒤에 도착하면 로그 화면에 '기기 상세' 헤더가 남는다.
        var onDevView = document.body.getAttribute('data-view') === 'dev';

        if (!d) {
            if (onDevView) JS2.shell.setMidHeader('기기 상세', null);
            el.appendChild(h('div', { class: 'empty' }, [
                h('b', { text: '선택된 기기가 없음' }),
                document.createTextNode('왼쪽 목록에서 기기를 고르면 상세와 컨트롤이 여기에 표시됨')
            ]));
            return;
        }

        // FR-DTL-01 헤더 = 기기명 + 연결 배지
        if (onDevView) {
            JS2.shell.setMidHeader(d.name,
                d.online ? { cls: 'live', text: '연결됨' } : { cls: 'off', text: '응답 없음' });
        }

        controls(d).forEach(function (n) { el.appendChild(n); });

        var pv = preview(d);
        if (pv) el.appendChild(pv);

        // FR-DTL-03 공통 기기 정보 — 값 없으면 '—' (NFR-CMN-01)
        var info = d.info || {};
        el.appendChild(h('div', { class: 'dsec' }, [
            h('div', { class: 'h2' }, [document.createTextNode('기기 정보')]),
            infoRow('프로토콜', info.protocol),
            infoRow('전력', info.watt != null ? info.watt.toFixed(1) + ' W' : null),
            infoRow('응답', info.latencyMs != null ? info.latencyMs + ' ms' : null),
            infoRow('펌웨어', info.fw),
            infoRow('마지막 수신', d.lastSeen ? ago(d.lastSeen) : null)
        ]));

        // FR-DTL-04 기기별 로그 — 최근 6건 역순 + 총 건수 + 전체 로그에서 보기
        var recent = JS2.log.forDevice(d.id, 6);
        var total = JS2.log.countFor(d.id);
        var body = h('div');
        if (recent.length) recent.forEach(function (r) { body.appendChild(JS2.log.row(r, true)); });
        else body.appendChild(h('div', { class: 'empty-inline', text: '이 기기에서 기록된 로그가 없음' }));

        el.appendChild(h('div', { class: 'dsec' }, [
            h('div', { class: 'h2' }, [
                document.createTextNode('이 기기 로그'),
                h('span', { class: 'cnt', text: total + '건' }),
                h('button', {
                    class: 'fchip', type: 'button', text: '전체 로그에서 보기', 'data-ctl': 'alllogs',
                    onclick: function () { JS2.log.searchFor(d.name); JS2.shell.setView('log'); }
                })
            ]),
            body
        ]));

        // 다시 그리기 전에 포커스가 있던 컨트롤로 되돌린다
        if (refocus) {
            var back = el.querySelector('[data-ctl="' + refocus.replace(/"/g, '') + '"]');
            if (back) { try { back.focus(); } catch (e) { /* noop */ } }
        }
    }

    function infoRow(k, v) {
        return h('div', { class: 'drow' }, [
            h('span', { class: 'k', text: k }),
            h('span', { class: 'v', text: v != null && v !== '' ? String(v) : '—' })
        ]);
    }

    function ctrlRow(k, kids) {
        return h('div', { class: 'drow' }, [h('span', { class: 'k', text: k })].concat(kids));
    }

    // ── §3.3 유형별 컨트롤 ───────────────────────────────────────────────────
    function controls(d) {
        var s = d.state || (d.state = {});
        var out = [];

        if (d.type === 'cam') {
            s.pipelines = s.pipelines || {};
            out.push(ctrlRow('파이프라인', [
                h('span', { class: 'pipe' }, CV.map(function (c) {
                    return h('button', {
                        class: 'pbtn', type: 'button', 'data-ctl': 'pipe:' + c[1],
                        'aria-pressed': String(!!s.pipelines[c[1]]),
                        onclick: function () {
                            if (!d.online) { rejectOffline(d, c[0] + ' 파이프라인'); return; }
                            s.pipelines[c[1]] = !s.pipelines[c[1]];
                            command(d, 'pipeline', { name: c[1], on: s.pipelines[c[1]] });
                            feedback(d, 'INFO', '파이프라인 ' + c[0] + ' ' + (s.pipelines[c[1]] ? 'ON' : 'OFF'),
                                c[0] + ' 인식 ' + (s.pipelines[c[1]] ? '켰음' : '껐음') + '.');
                            renderDetail(); renderList();
                        }
                    }, [svg(c[2], 14), document.createTextNode(c[0])]);
                }))
            ]));

            // FR-DTL-06 상태에 따라 하나만 (S-10 해소)
            out.push(ctrlRow('캡처', [
                h('button', {
                    class: 'act' + (s.running ? ' stop' : ''), type: 'button',
                    'data-ctl': 'capture', text: s.running ? '정지' : '시작',
                    onclick: function () {
                        if (!d.online) { rejectOffline(d, '캡처'); return; }
                        s.running = !s.running;
                        command(d, 'capture', { on: s.running });
                        feedback(d, 'OK', s.running ? '캡처 시작' : '캡처 정지',
                            s.running ? '캡처 시작함.' : '캡처 정지함.');
                        renderDetail(); renderList();
                    }
                }),
                select_(['auto', 'DirectShow', 'MSMF'], s.backend || 'auto', function (v) {
                    s.backend = v;
                    command(d, 'backend', { backend: v });
                    feedback(d, 'INFO', '캡처 백엔드 ' + v, '백엔드 ' + v + '로 바꿨음.');
                }, function (v) { return '백엔드 ' + v; })
            ]));

        } else if (d.type === 'light') {
            out.push(sliderRow(d, '밝기', 'brightness', 0, 100, 1, '%', function (v) {
                return v + '%';
            }));
            out.push(sliderRow(d, '색온도', 'kelvin', 2700, 6500, 100, 'K', function (v) {
                return v + 'K';
            }));
            out.push(ctrlRow('프리셋', [
                h('span', { class: 'pipe' }, [['주광', 'day', 5700], ['전구색', 'warm', 2900], ['취침', 'night', 2700]]
                    .map(function (p) {
                        return h('button', {
                            class: 'pbtn', type: 'button', 'data-ctl': 'preset:' + p[1],
                            'aria-pressed': String(s.preset === p[1]),
                            text: p[0],
                            onclick: function () {
                                if (!d.online) { rejectOffline(d, '프리셋'); return; }
                                s.preset = p[1]; s.kelvin = p[2];
                                if (p[1] === 'night') s.brightness = 15;
                                command(d, 'preset', { preset: p[1] });
                                feedback(d, 'INFO', '프리셋 ' + p[0], p[0] + '으로 맞췄음.');
                                renderDetail(); renderList();
                            }
                        });
                    }))
            ]));

        } else if (d.type === 'fan') {
            out.push(ctrlRow('풍량', [
                h('span', { class: 'pipe' }, [1, 2, 3].map(function (n) {
                    return h('button', {
                        class: 'pbtn', type: 'button', text: n + '단', 'data-ctl': 'speed:' + n,
                        'aria-pressed': String(s.speed === n),
                        onclick: function () {
                            if (!d.online) { rejectOffline(d, '풍량'); return; }
                            s.speed = n; d.power = true;
                            command(d, 'speed', { speed: n });
                            feedback(d, 'OK', '풍량 ' + n + '단', '풍량 ' + n + '단으로 올렸음.');
                            renderDetail(); renderList();
                        }
                    });
                }))
            ]));
            out.push(ctrlRow('회전', [
                h('span', { class: 'pipe' }, [['켜짐', true], ['꺼짐', false]].map(function (p) {
                    return h('button', {
                        class: 'pbtn', type: 'button', text: p[0], 'data-ctl': 'swing:' + p[1],
                        'aria-pressed': String(!!s.swing === p[1]),
                        onclick: function () {
                            if (!d.online) { rejectOffline(d, '회전'); return; }
                            s.swing = p[1];
                            command(d, 'swing', { on: p[1] });
                            feedback(d, 'INFO', '회전 ' + (p[1] ? 'ON' : 'OFF'), '회전 ' + p[0] + '.');
                            renderDetail(); renderList();
                        }
                    });
                }))
            ]));
            out.push(ctrlRow('타이머', [
                h('span', { class: 'pipe' }, [['없음', null], ['30분', 30], ['1시간', 60], ['2시간', 120]]
                    .map(function (p) {
                        return h('button', {
                            class: 'pbtn', type: 'button', text: p[0], 'data-ctl': 'timer:' + p[1],
                            'aria-pressed': String((s.timerMin || null) === p[1]),
                            onclick: function () {
                                if (!d.online) { rejectOffline(d, '타이머'); return; }
                                s.timerMin = p[1];
                                command(d, 'timer', { minutes: p[1] });
                                feedback(d, 'INFO', '타이머 ' + p[0],
                                    p[1] ? p[0] + ' 뒤에 끄도록 맞췄음.' : '타이머 해제했음.');
                                renderDetail();
                            }
                        });
                    }))
            ]));

        } else if (d.type === 'sensor') {
            // 읽기 전용 (§3.3)
            out.push(infoRow('온도', s.tempC != null ? s.tempC.toFixed(1) + '℃' : null));
            out.push(infoRow('습도', s.humidity != null ? s.humidity + '%' : null));
            out.push(infoRow('배터리', s.battery != null ? s.battery + '%' : null));
            var trend = sensorTrend(d);
            if (trend) out.push(trend);

        } else {
            out.push(infoRow('컨트롤', null));
        }

        return out;
    }

    function rejectOffline(d, what) {
        JS2.shell.say(d.name + '이(가) 응답 안 함. ' + what + '은(는) 재연결 뒤에.');
        JS2.log.add('WARN', '오프라인 기기 조작 거부 — ' + what, d.id, d.name);
    }

    function select_(options, value, onChange, labelFn) {
        var sel = h('select', { class: 'sel', 'data-ctl': 'select', onchange: function () { onChange(sel.value); } },
            options.map(function (o) {
                return h('option', { value: o, text: labelFn ? labelFn(o) : o, selected: o === value });
            }));
        return sel;
    }

    function sliderRow(d, label, key, min, max, step, unit, fmt) {
        var s = d.state;
        var out = h('span', { class: 'v', text: s[key] != null ? fmt(s[key]) : '—' });
        var input = h('input', {
            class: 'slider', type: 'range', min: min, max: max, step: step, 'data-ctl': key,
            value: s[key] != null ? s[key] : min,
            'aria-label': d.name + ' ' + label,
            oninput: function () { out.textContent = fmt(Number(input.value)); },
            onchange: function () {
                if (!d.online) { rejectOffline(d, label); renderDetail(); return; }
                s[key] = Number(input.value);
                if (key === 'brightness') { d.power = s[key] > 0; }
                command(d, key, { value: s[key] });
                feedback(d, 'INFO', label + ' ' + fmt(s[key]), label + ' ' + fmt(s[key]) + '로 맞췄음.');
                renderList();
            }
        });
        return ctrlRow(label, [input, out]);
    }

    // 센서 추이 그래프 (§3.3 권장) — 값이 쌓인 뒤에만 노출
    function sensorTrend(d) {
        var hist = d.state && d.state.history;
        if (!hist || hist.length < 2) return null;
        var max = Math.max.apply(null, hist), min = Math.min.apply(null, hist);
        var span = (max - min) || 1;
        var pts = hist.map(function (v, i) {
            return (i / (hist.length - 1) * 100).toFixed(1) + ',' + (33 - (v - min) / span * 32).toFixed(1);
        }).join(' ');
        return h('div', { class: 'dsec' }, [
            h('div', { class: 'h2' }, [document.createTextNode('온도 추이')]),
            h('div', {
                html: '<svg class="spark" viewBox="0 0 100 34" preserveAspectRatio="none" aria-hidden="true">'
                    + '<polyline fill="none" stroke="var(--mint)" stroke-width="1.4" points="' + pts + '"/></svg>'
            })
        ]);
    }

    // ── 미리보기 (§3.3 빈 상태 규칙 — S-1 해소) ───────────────────────────────
    function preview(d) {
        if (d.type !== 'cam') return null;                 // 미리보기가 있는 유형만
        var s = d.state || {};

        if (!d.online) {
            return h('div', { class: 'prev' }, [
                h('div', { class: 'ph' }, [
                    h('b', { text: '미리보기 없음' }),
                    document.createTextNode('기기가 응답하지 않음 · ' + ago(d.lastSeen)),
                    h('br'),
                    h('button', {
                        class: 'fix', type: 'button', text: '재연결 시도', 'data-ctl': 'fix',
                        onclick: function () {
                            feedback(d, 'INFO', '재연결 시도', '재연결 시도 중임.');
                            command(d, 'reconnect', {}).then(function (r) {
                                if (r && r.ok && r.state) { d.online = true; d.state = r.state; }
                                else JS2.log.add('ERROR', '재연결 실패 · 호스트 도달 불가', d.id, d.name);
                                renderList(); renderDetail();
                            });
                        }
                    })
                ])
            ]);
        }

        if (!s.running) {
            return h('div', { class: 'prev' }, [
                h('div', { class: 'ph' }, [
                    h('b', { text: '미리보기 없음' }),
                    document.createTextNode('캡처가 시작되지 않았음'),
                    h('br'),
                    h('button', {
                        class: 'fix', type: 'button', text: '캡처 시작', 'data-ctl': 'fix',
                        onclick: function () {
                            s.running = true;
                            command(d, 'capture', { on: true });
                            feedback(d, 'OK', '캡처 시작', '캡처 시작함.');
                            renderDetail(); renderList();
                        }
                    })
                ])
            ]);
        }

        var act = CV.filter(function (c) { return s.pipelines && s.pipelines[c[1]]; })
                    .map(function (c) { return c[0]; });

        // 프레임이 이미 와 있으면 그것부터 보여준다(뷰 재생성 시 깜빡임 방지)
        var frame = frames[d.id];
        var img = h('img', { class: 'frame', alt: d.name + ' 미리보기', hidden: !frame });
        if (frame) img.src = frame;

        return h('div', { class: 'prev' }, [
            img,
            h('div', { class: 'scanbox' }),
            h('div', { class: 'badge', text: s.width + '×' + s.height + ' · ' + s.fps + ' fps'
                + (act.length ? ' · ' + act.join('+') : '') }),
            frame ? null : h('div', { class: 'ph' }, [
                h('b', { text: '스트림 수신 대기' }),
                document.createTextNode('장치 어댑터가 프레임을 보내면 여기에 표시됨')
            ])
        ]);
    }

    // ── 카메라 프레임 수신 ───────────────────────────────────────────────────
    // 어댑터가 밀어주는 계약:
    //   Python:  gui.push_js("secondEvent", "frame", {"deviceId": "...", "jpeg": "<base64>"})
    //   또는     {"deviceId": "...", "dataUrl": "data:image/jpeg;base64,..."}
    // 미리보기용이라 낮은 fps 를 전제한다(초당 수 장). 고fps 스트림이 필요해지면
    // 여기만 MediaSource/WebRTC 로 바꾸면 되고 나머지 UI 는 그대로다.
    var frames = {};                      // deviceId → dataUrl (마지막 프레임만 보관)

    function applyFrame(msg) {
        if (!msg || !msg.deviceId) return;
        var url = msg.dataUrl || (msg.jpeg ? 'data:image/jpeg;base64,' + msg.jpeg : null);
        if (!url) return;
        frames[msg.deviceId] = url;

        // 지금 보고 있는 기기면 img 만 갈아끼운다 — 상세 뷰를 통째로 다시 그리면
        // 프레임마다 DOM 을 재생성하게 된다.
        if (curId !== msg.deviceId) return;
        var el = $('view-dev');
        var img = el && el.querySelector('.prev .frame');
        if (img) {
            img.src = url;
            img.hidden = false;
            var ph = el.querySelector('.prev .ph');
            if (ph) ph.remove();
        } else {
            renderDetail();               // 아직 미리보기 자리가 없으면 한 번만 다시 그린다
        }
    }

    // ── 어댑터 로드 ──────────────────────────────────────────────────────────
    function normalize(d) {
        return {
            id: String(d.id),
            name: String(d.name || d.id),
            type: ['cam', 'light', 'fan', 'sensor'].indexOf(d.type) >= 0 ? d.type : 'other',
            online: !!d.online,
            power: !!d.power,
            state: d.state && typeof d.state === 'object' ? d.state : {},
            info: d.info && typeof d.info === 'object' ? d.info : {},
            lastSeen: Number(d.lastSeen) || 0
        };
    }

    function load() {
        var b = bridge();
        var p = (b && typeof b.deviceList === 'function')
            ? b.deviceList().catch(function () { return { ok: false }; })
            : Promise.resolve({ ok: false });

        return p.then(function (r) {
            if (r && r.ok && Array.isArray(r.devices)) {
                var wasDemo = demoMode;
                demoMode = false;
                // 같은 id 는 **같은 객체를 갱신**한다 — 통째로 새 객체로 바꾸면 열려 있는 상세의 조작부가 옛 객체를
                // 붙잡고 있어서, 15초 뒤 '풍량 3단'을 눌러도 화면이 새 객체(2단)로 되돌아갔다(감사).
                var byId = {};
                if (!wasDemo) devices.forEach(function (d) { byId[d.id] = d; });
                devices = r.devices.map(normalize).map(function (n) {
                    var old = byId[n.id];
                    if (!old) return n;
                    for (var k in n) if (n.hasOwnProperty(k)) old[k] = n[k];
                    return old;
                });
                if (wasDemo) JS2.log.add('OK', '장치 어댑터 연결됨 — 실제 기기 ' + devices.length + '대', null, null);
            } else if (!demoMode && !devices.length) {
                // 데모 기기는 **들어갈 때 한 번만** 만든다 — 15초마다 다시 만들어 모든 조작이 원상복구됐다.
                // (실제 기기를 보던 중 한 번 실패한 것은 그대로 둔다.)
                JS2.log.add('WARN', '장치 어댑터 없음 — 데모 기기로 표시', null, null);
                demoMode = true;
                devices = demoDevices();
            }
            if (curId && !current()) curId = null;
            renderList();
            renderDetail();
        });
    }

    function init() {
        wireInteractionGuard();
        renderList();
        load();
        // 어댑터가 나중에 붙을 수 있으므로 주기적으로 다시 물어본다(데모 모드일 때만 자주).
        refreshTimer = setInterval(function () { load(); }, 15000);
    }

    window.JS2.devices = {
        init: init,
        reload: load,
        renderDetail: renderDetail,
        renderList: renderList,
        hasSelection: function () { return !!current(); },
        selected: current,
        applyFrame: applyFrame,
        /** 백엔드가 밀어준 기기 상태 변경 (푸시). */
        applyUpdate: function (patch) {
            if (!patch || !patch.id) return;
            var d = devices.filter(function (x) { return x.id === patch.id; })[0];
            if (!d) return;
            var wasOnline = d.online;

            Object.keys(patch).forEach(function (k) {
                if (k === 'id') return;
                // state/info 는 **부분 갱신**이다. 통째로 갈아끼우면 어댑터가 온도만 보냈을 때
                // 밝기·파이프라인 같은 나머지 상태가 사라진다.
                if ((k === 'state' || k === 'info') && patch[k] && typeof patch[k] === 'object') {
                    d[k] = Object.assign({}, d[k] || {}, patch[k]);
                } else {
                    d[k] = patch[k];
                }
            });

            // 센서 추이 그래프(§3.3 권장) — 어댑터가 history 를 안 주면 여기서 직접 쌓는다.
            if (d.type === 'sensor' && d.state && d.state.tempC != null) {
                var hist = Array.isArray(d.state.history) ? d.state.history : [];
                if (hist[hist.length - 1] !== d.state.tempC) hist = hist.concat([d.state.tempC]);
                d.state.history = hist.slice(-SENSOR_HISTORY);
            }

            renderList();
            if (curId === d.id) renderDetail();
            if (wasOnline && !d.online) {
                JS2.log.add('ERROR', '연결 끊김', d.id, d.name);
                JS2.shell.alert(d.name + ' 연결이 끊겼음. 확인 필요함.');
            }
        }
    };
})();
