"""
JARVIS 스타일 GUI 구현 - 아이언맨 테마
디버그 인터페이스용 GUI
"""
import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox
from typing import Dict, List, Optional, Any, Callable
from datetime import datetime
import threading

from .interfaces import GUIInterface, MCUStatus


class TkinterGUI(GUIInterface):
    """JARVIS 스타일 GUI - 아이언맨 테마"""
    
    # JARVIS 색상 팔레트
    COLORS = {
        'bg_dark': '#0a0a0a',      # 거의 검은 배경
        'bg_panel': '#1a1a2e',     # 다크 블루 패널
        'bg_accent': '#16213e',    # 어두운 블루 액센트
        'neon_blue': '#00d4ff',    # 네온 블루
        'neon_gold': '#ffd700',    # 골드
        'neon_red': '#ff0040',     # 레드
        'text_primary': '#e0e0e0', # 밝은 회색 텍스트
        'text_secondary': '#a0a0a0', # 회색 텍스트
        'success': '#00ff88',      # 그린
        'warning': '#ffaa00',      # 오렌지
        'error': '#ff0040',        # 레드
    }
    
    def __init__(self, config: Optional[Any] = None):
        self.config = config
        self.root: Optional[tk.Tk] = None
        self.callbacks: Dict[str, Callable] = {}
        
        # UI 컴포넌트
        self.mcu_status_labels: Dict[str, tk.Label] = {}
        self.device_listbox: Optional[tk.Listbox] = None
        self.command_entry: Optional[tk.Entry] = None
        self.data_log: Optional[scrolledtext.ScrolledText] = None
        self.mcu_combobox: Optional[ttk.Combobox] = None
        self.status_frame: Optional[tk.Frame] = None
        self.hex_viewer: Optional[scrolledtext.ScrolledText] = None
        self.stats_labels: Dict[str, tk.Label] = {}
        
        # 디버그 통계
        self.stats = {
            'tx_packets': 0,
            'rx_packets': 0,
            'tx_bytes': 0,
            'rx_bytes': 0,
            'errors': 0,
            'last_tx_time': None,
            'last_rx_time': None,
            'avg_latency': 0.0,
            'latency_samples': []
        }
        
        # 디버그 설정
        self.debug_mode = True
        self.show_hex = False
        self.show_timestamps = True
        self.log_level = 'DEBUG'  # DEBUG, INFO, WARNING, ERROR
        self.capture_enabled = False
        self.captured_data = []
        
        # 전체 화면 상태
        self.is_fullscreen = False
        
        # 데이터 로그 최대 라인 수
        self.max_log_lines = 2000  # 디버그용으로 증가
        if config:
            ui_config = config.get("ui", {})
            self.max_log_lines = ui_config.get("max_log_lines", 2000)
    
    def initialize(self, parent_window: Optional[tk.Tk] = None) -> bool:
        """GUI 초기화
        
        Args:
            parent_window: 부모 윈도우 (None이면 독립 창, 있으면 Toplevel)
        """
        # 이미 초기화된 경우 중복 초기화 방지
        if self.root is not None:
            return True
        
        try:
            # 부모 윈도우가 있으면 Toplevel, 없으면 독립 창
            if parent_window:
                self.root = tk.Toplevel(parent_window)
                self.root.transient(parent_window)  # 부모 위에 표시
            else:
                self.root = tk.Tk()
            
            self.root.title("JARVIS - MCU 디버그 인터페이스")
            
            # 윈도우 크기 설정 (디버그용으로 더 넓게)
            width = 1600
            height = 900
            if self.config:
                ui_config = self.config.get("ui", {})
                width = ui_config.get("window_width", 1600)
                height = ui_config.get("window_height", 900)
            
            # 화면 중앙에 배치
            screen_width = self.root.winfo_screenwidth()
            screen_height = self.root.winfo_screenheight()
            x = (screen_width - width) // 2
            y = (screen_height - height) // 2
            self.root.geometry(f"{width}x{height}+{x}+{y}")
            
            # 창 크기 조절 가능하게 설정
            self.root.resizable(True, True)
            # 최소 크기 설정 (너무 작아지지 않도록)
            self.root.minsize(800, 600)
            
            # 다크 테마 적용
            self.root.configure(bg=self.COLORS['bg_dark'])
            
            # ttk 스타일 설정
            self._setup_ttk_styles()
            
            # 종료 이벤트 처리
            self.root.protocol("WM_DELETE_WINDOW", self.close)
            
            # F11 키로 전체 화면 토글
            self.root.bind("<F11>", lambda e: self._toggle_fullscreen())
            # ESC 키로 전체 화면 해제
            self.root.bind("<Escape>", lambda e: self._exit_fullscreen() if self.is_fullscreen else None)
            
            return self.create_main_window()
        except Exception as e:
            print(f"GUI 초기화 실패: {e}")
            return False
    
    def _create_jarvis_label(self, parent, text: str, font_size: int = 12, 
                            color: str = None, bold: bool = False) -> tk.Label:
        """JARVIS 스타일 라벨 생성"""
        if color is None:
            color = self.COLORS['neon_blue']
        
        font_family = ('Consolas', 'Courier New', 'monospace')
        font_weight = 'bold' if bold else 'normal'
        
        label = tk.Label(
            parent,
            text=text,
            bg=self.COLORS['bg_dark'],
            fg=color,
            font=(font_family, font_size, font_weight),
            anchor='w'
        )
        return label
    
    def _create_jarvis_button(self, parent, text: str, command: Callable, 
                             color: str = None) -> tk.Button:
        """JARVIS 스타일 버튼 생성"""
        if color is None:
            color = self.COLORS['neon_blue']
        
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=self.COLORS['bg_panel'],
            fg=color,
            activebackground=self.COLORS['bg_accent'],
            activeforeground=color,
            font=('Consolas', 10, 'bold'),
            relief=tk.FLAT,
            borderwidth=2,
            padx=15,
            pady=8,
            cursor='hand2'
        )
        
        # 호버 효과
        def on_enter(e):
            btn.config(bg=self.COLORS['bg_accent'], relief=tk.RAISED)
        def on_leave(e):
            btn.config(bg=self.COLORS['bg_panel'], relief=tk.FLAT)
        
        btn.bind("<Enter>", on_enter)
        btn.bind("<Leave>", on_leave)
        
        return btn
    
    def _create_jarvis_entry(self, parent, width: int = 30) -> tk.Entry:
        """JARVIS 스타일 입력 필드 생성"""
        entry = tk.Entry(
            parent,
            bg=self.COLORS['bg_panel'],
            fg=self.COLORS['neon_blue'],
            insertbackground=self.COLORS['neon_blue'],
            font=('Consolas', 11),
            relief=tk.FLAT,
            borderwidth=2,
            selectbackground=self.COLORS['bg_accent'],
            selectforeground=self.COLORS['neon_blue']
        )
        return entry
    
    def _setup_ttk_styles(self):
        """ttk 스타일 설정"""
        style = ttk.Style()
        style.theme_use('clam')
        
        # Combobox 스타일
        style.configure('Jarvis.TCombobox',
                       fieldbackground=self.COLORS['bg_panel'],
                       background=self.COLORS['bg_panel'],
                       foreground=self.COLORS['neon_blue'],
                       borderwidth=0,
                       relief=tk.FLAT)
        style.map('Jarvis.TCombobox',
                 fieldbackground=[('readonly', self.COLORS['bg_panel'])],
                 selectbackground=[('readonly', self.COLORS['bg_accent'])],
                 selectforeground=[('readonly', self.COLORS['neon_blue'])])
    
    def _create_jarvis_frame(self, parent, title: str = "") -> tk.Frame:
        """JARVIS 스타일 프레임 생성"""
        frame = tk.Frame(
            parent,
            bg=self.COLORS['bg_panel'],
            relief=tk.FLAT,
            borderwidth=2
        )
        
        if title:
            title_label = self._create_jarvis_label(
                frame, 
                f"▶ {title}", 
                font_size=11, 
                color=self.COLORS['neon_gold'],
                bold=True
            )
            title_label.pack(anchor='w', padx=10, pady=(10, 5))
        
        return frame
    
    def create_main_window(self) -> bool:
        """메인 윈도우 생성"""
        try:
            # 메인 컨테이너
            main_container = tk.Frame(self.root, bg=self.COLORS['bg_dark'])
            main_container.pack(fill=tk.BOTH, expand=True, padx=15, pady=15)
            
            # 상단 헤더
            header = tk.Frame(main_container, bg=self.COLORS['bg_dark'])
            header.pack(fill=tk.X, pady=(0, 15))
            
            title = self._create_jarvis_label(
                header,
                "JARVIS - Just A Rather Very Intelligent System",
                font_size=18,
                color=self.COLORS['neon_gold'],
                bold=True
            )
            title.pack(side=tk.LEFT)
            
            # 헤더 버튼 프레임
            header_buttons = tk.Frame(header, bg=self.COLORS['bg_dark'])
            header_buttons.pack(side=tk.RIGHT)
            
            # 전체 화면 버튼
            fullscreen_btn = self._create_jarvis_button(
                header_buttons,
                "⛶ FULLSCREEN",
                self._toggle_fullscreen,
                self.COLORS['neon_blue']
            )
            fullscreen_btn.pack(side=tk.LEFT, padx=(0, 10))
            
            status_indicator = self._create_jarvis_label(
                header_buttons,
                "● ONLINE",
                font_size=10,
                color=self.COLORS['success']
            )
            status_indicator.pack(side=tk.LEFT, padx=(0, 10))
            
            # 메인 콘텐츠 영역
            content_frame = tk.Frame(main_container, bg=self.COLORS['bg_dark'])
            content_frame.pack(fill=tk.BOTH, expand=True)
            content_frame.columnconfigure(0, weight=1, minsize=280)
            content_frame.columnconfigure(1, weight=2, minsize=500)
            content_frame.columnconfigure(2, weight=1, minsize=300)
            content_frame.rowconfigure(0, weight=1)
            
            # 왼쪽 패널
            left_panel = self._create_jarvis_frame(content_frame, "SYSTEM STATUS")
            left_panel.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S), padx=(0, 10))
            left_panel.columnconfigure(0, weight=1)
            
            # 블루투스 장치 섹션
            device_section = tk.Frame(left_panel, bg=self.COLORS['bg_panel'])
            device_section.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
            
            scan_btn = self._create_jarvis_button(
                device_section,
                "SCAN DEVICES",
                self._on_scan_devices,
                self.COLORS['neon_blue']
            )
            scan_btn.pack(fill=tk.X, pady=(0, 10))
            
            # 장치 목록
            device_list_frame = tk.Frame(device_section, bg=self.COLORS['bg_panel'])
            device_list_frame.pack(fill=tk.BOTH, expand=True)
            
            listbox_label = self._create_jarvis_label(
                device_list_frame,
                "BLUETOOTH DEVICES:",
                font_size=9,
                color=self.COLORS['text_secondary']
            )
            listbox_label.pack(anchor='w', pady=(0, 5))
            
            scrollbar = tk.Scrollbar(device_list_frame, bg=self.COLORS['bg_accent'], 
                                    troughcolor=self.COLORS['bg_panel'])
            scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            
            self.device_listbox = tk.Listbox(
                device_list_frame,
                bg=self.COLORS['bg_accent'],
                fg=self.COLORS['neon_blue'],
                selectbackground=self.COLORS['neon_blue'],
                selectforeground=self.COLORS['bg_dark'],
                font=('Consolas', 9),
                relief=tk.FLAT,
                borderwidth=0,
                yscrollcommand=scrollbar.set,
                height=8
            )
            self.device_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            scrollbar.config(command=self.device_listbox.yview)
            
            # MCU 상태 섹션
            self.status_frame = tk.Frame(left_panel, bg=self.COLORS['bg_panel'])
            self.status_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
            
            status_title = self._create_jarvis_label(
                self.status_frame,
                "MCU STATUS:",
                font_size=9,
                color=self.COLORS['text_secondary']
            )
            status_title.pack(anchor='w', pady=(0, 10))
            
            # 중앙 패널 (명령 및 로그)
            center_panel = tk.Frame(content_frame, bg=self.COLORS['bg_dark'])
            center_panel.grid(row=0, column=1, sticky=(tk.W, tk.E, tk.N, tk.S), padx=(0, 10))
            center_panel.columnconfigure(0, weight=1)
            center_panel.rowconfigure(1, weight=1)
            
            # 오른쪽 패널 (디버그 도구)
            right_panel = tk.Frame(content_frame, bg=self.COLORS['bg_dark'])
            right_panel.grid(row=0, column=2, sticky=(tk.W, tk.E, tk.N, tk.S))
            right_panel.columnconfigure(0, weight=1)
            right_panel.rowconfigure(1, weight=1)
            
            # 명령 전송 섹션
            command_frame = self._create_jarvis_frame(center_panel, "COMMAND INTERFACE")
            command_frame.grid(row=0, column=0, sticky=(tk.W, tk.E), pady=(0, 15))
            command_frame.columnconfigure(1, weight=1)
            
            cmd_inner = tk.Frame(command_frame, bg=self.COLORS['bg_panel'])
            cmd_inner.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
            
            # MCU 선택
            mcu_label = self._create_jarvis_label(
                cmd_inner,
                "TARGET MCU:",
                font_size=10,
                color=self.COLORS['text_primary']
            )
            mcu_label.grid(row=0, column=0, padx=(0, 10), pady=(0, 10), sticky=tk.W)
            
            self.mcu_combobox = ttk.Combobox(
                cmd_inner,
                state="readonly",
                width=20,
                font=('Consolas', 10),
                style='Jarvis.TCombobox'
            )
            self.mcu_combobox.grid(row=0, column=1, padx=(0, 10), pady=(0, 10), sticky=tk.W)
            
            refresh_btn = self._create_jarvis_button(
                cmd_inner,
                "REFRESH",
                self._on_refresh_status,
                self.COLORS['neon_gold']
            )
            refresh_btn.grid(row=0, column=2, padx=(10, 0), pady=(0, 10))
            
            # 명령 입력
            cmd_label = self._create_jarvis_label(
                cmd_inner,
                "COMMAND:",
                font_size=10,
                color=self.COLORS['text_primary']
            )
            cmd_label.grid(row=1, column=0, padx=(0, 10), sticky=tk.W)
            
            self.command_entry = self._create_jarvis_entry(cmd_inner, width=40)
            self.command_entry.grid(row=1, column=1, padx=(0, 10), sticky=(tk.W, tk.E))
            self.command_entry.bind("<Return>", lambda e: self._on_send_command_click())
            
            send_btn = self._create_jarvis_button(
                cmd_inner,
                "SEND",
                self._on_send_command_click,
                self.COLORS['neon_blue']
            )
            send_btn.grid(row=1, column=2, padx=(10, 0))
            
            cmd_inner.columnconfigure(1, weight=1)
            
            # 데이터 로그 섹션
            log_frame = self._create_jarvis_frame(center_panel, "DATA STREAM")
            log_frame.grid(row=1, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
            log_frame.columnconfigure(0, weight=1)
            log_frame.rowconfigure(0, weight=1)
            
            log_inner = tk.Frame(log_frame, bg=self.COLORS['bg_panel'])
            log_inner.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
            log_inner.columnconfigure(0, weight=1)
            log_inner.rowconfigure(0, weight=1)
            
            # 로그 필터 및 옵션
            log_options = tk.Frame(log_inner, bg=self.COLORS['bg_panel'])
            log_options.grid(row=0, column=0, sticky=(tk.W, tk.E), pady=(0, 5))
            
            # 로그 레벨 필터
            level_label = self._create_jarvis_label(
                log_options,
                "LOG LEVEL:",
                font_size=8,
                color=self.COLORS['text_secondary']
            )
            level_label.pack(side=tk.LEFT, padx=(0, 5))
            
            self.log_level_var = tk.StringVar(value=self.log_level)
            level_combo = ttk.Combobox(
                log_options,
                textvariable=self.log_level_var,
                values=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
                state="readonly",
                width=10,
                font=('Consolas', 8),
                style='Jarvis.TCombobox'
            )
            level_combo.pack(side=tk.LEFT, padx=(0, 10))
            level_combo.bind('<<ComboboxSelected>>', self._on_log_level_change)
            
            # HEX 표시 토글
            self.hex_toggle_var = tk.BooleanVar(value=self.show_hex)
            hex_check = tk.Checkbutton(
                log_options,
                text="HEX",
                variable=self.hex_toggle_var,
                command=self._on_hex_toggle,
                bg=self.COLORS['bg_panel'],
                fg=self.COLORS['neon_blue'],
                selectcolor=self.COLORS['bg_accent'],
                activebackground=self.COLORS['bg_panel'],
                activeforeground=self.COLORS['neon_blue'],
                font=('Consolas', 8)
            )
            hex_check.pack(side=tk.LEFT, padx=(0, 10))
            
            # 캡처 토글
            self.capture_toggle_var = tk.BooleanVar(value=self.capture_enabled)
            capture_check = tk.Checkbutton(
                log_options,
                text="CAPTURE",
                variable=self.capture_toggle_var,
                command=self._on_capture_toggle,
                bg=self.COLORS['bg_panel'],
                fg=self.COLORS['neon_gold'],
                selectcolor=self.COLORS['bg_accent'],
                activebackground=self.COLORS['bg_panel'],
                activeforeground=self.COLORS['neon_gold'],
                font=('Consolas', 8)
            )
            capture_check.pack(side=tk.LEFT)
            
            self.data_log = scrolledtext.ScrolledText(
                log_inner,
                bg=self.COLORS['bg_accent'],
                fg=self.COLORS['neon_blue'],
                insertbackground=self.COLORS['neon_blue'],
                font=('Consolas', 8),
                relief=tk.FLAT,
                borderwidth=0,
                wrap=tk.WORD,
                state=tk.DISABLED,
                height=20
            )
            self.data_log.grid(row=1, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
            
            # 초기 메시지
            self._add_log_message("JARVIS", "System initialized. Ready for commands.", self.COLORS['success'])
            self._add_log_message("DEBUG", "Debug mode: ENABLED", self.COLORS['neon_blue'])
            self._add_log_message("DEBUG", "Log level: " + self.log_level, self.COLORS['neon_blue'])
            self._add_log_message("JARVIS", "Waiting for MCU connections...", self.COLORS['text_secondary'])
            
            log_btn_frame = tk.Frame(log_inner, bg=self.COLORS['bg_panel'])
            log_btn_frame.grid(row=2, column=0, pady=(10, 0))
            
            clear_btn = self._create_jarvis_button(
                log_btn_frame,
                "CLEAR LOG",
                self._clear_log,
                self.COLORS['text_secondary']
            )
            clear_btn.pack(side=tk.LEFT, padx=(0, 5))
            
            save_btn = self._create_jarvis_button(
                log_btn_frame,
                "SAVE LOG",
                self._save_log,
                self.COLORS['neon_gold']
            )
            save_btn.pack(side=tk.LEFT)
            
            # 디버그 패널 생성
            self._create_debug_panel(right_panel)
            
            return True
        except Exception as e:
            print(f"메인 윈도우 생성 실패: {e}")
            return False
    
    def _add_log_message(self, source: str, message: str, color: str = None):
        """로그 메시지 추가 (JARVIS 스타일)"""
        if not self.data_log:
            return
        
        if color is None:
            color = self.COLORS['neon_blue']
        
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        log_message = f"[{timestamp}] <{source}> {message}\n"
        
        def update():
            self.data_log.config(state=tk.NORMAL)
            self.data_log.insert(tk.END, log_message)
            # 색상 태그 적용 (간단한 버전)
            start = self.data_log.index(tk.END + "-1c linestart")
            end = self.data_log.index(tk.END + "-1c lineend")
            self.data_log.tag_add(f"color_{len(self.data_log.get('1.0', tk.END))}", start, end)
            self.data_log.tag_config(f"color_{len(self.data_log.get('1.0', tk.END))}", foreground=color)
            
            # 최대 라인 수 제한
            lines = self.data_log.get("1.0", tk.END).split('\n')
            if len(lines) > self.max_log_lines:
                self.data_log.delete("1.0", f"{len(lines) - self.max_log_lines}.0")
            
            self.data_log.see(tk.END)
            self.data_log.config(state=tk.DISABLED)
        
        if self.root:
            self.root.after(0, update)
    
    def update_mcu_status(self, mcu_id: str, status: MCUStatus) -> None:
        """MCU 상태 업데이트"""
        if not self.root or not self.status_frame:
            return
        
        def update():
            # 기존 라벨 제거
            if mcu_id in self.mcu_status_labels:
                self.mcu_status_labels[mcu_id].destroy()
            
            # 상태 색상 및 텍스트
            status_config = {
                MCUStatus.CONNECTED: (self.COLORS['success'], "● ONLINE"),
                MCUStatus.DISCONNECTED: (self.COLORS['text_secondary'], "○ OFFLINE"),
                MCUStatus.ERROR: (self.COLORS['error'], "✗ ERROR"),
                MCUStatus.BUSY: (self.COLORS['warning'], "◐ PROCESSING")
            }
            
            color, status_text = status_config.get(status, (self.COLORS['text_secondary'], "UNKNOWN"))
            
            # 상태 표시
            status_label = self._create_jarvis_label(
                self.status_frame,
                f"{mcu_id.upper()}: {status_text}",
                font_size=10,
                color=color,
                bold=True
            )
            status_label.pack(anchor='w', pady=5)
            self.mcu_status_labels[mcu_id] = status_label
        
        self.root.after(0, update)
    
    def display_received_data(self, mcu_id: str, data: str) -> None:
        """블루투스로 수신된 데이터를 인터페이스에 표시"""
        import time
        
        # 통계 업데이트
        self.stats['rx_packets'] += 1
        self.stats['rx_bytes'] += len(data.encode('utf-8', errors='ignore'))
        self.stats['last_rx_time'] = time.time()
        
        # 지연 시간 계산
        if self.stats['last_tx_time'] and self.stats['last_rx_time']:
            latency = (self.stats['last_rx_time'] - self.stats['last_tx_time']) * 1000
            self.stats['latency_samples'].append(latency)
            if len(self.stats['latency_samples']) > 100:
                self.stats['latency_samples'].pop(0)
            if self.stats['latency_samples']:
                self.stats['avg_latency'] = sum(self.stats['latency_samples']) / len(self.stats['latency_samples'])
        
        # 캡처
        if self.capture_enabled:
            self.captured_data.append({
                'time': datetime.now(),
                'direction': 'RX',
                'mcu_id': mcu_id,
                'data': data
            })
        
        # 로그 표시
        if self.show_hex:
            hex_data = ' '.join(f'{b:02X}' for b in data.encode('utf-8', errors='ignore'))
            self._add_log_message(f"RX-{mcu_id.upper()}", f"{data} [HEX: {hex_data}]", self.COLORS['success'])
        else:
            self._add_log_message(f"RX-{mcu_id.upper()}", data, self.COLORS['success'])
        
        # HEX 덤프
        self._add_hex_dump(data, f"RX-{mcu_id.upper()}")
        
        # 통계 표시 업데이트
        self._update_stats_display()
    
    def display_sent_command(self, mcu_id: str, command: str) -> None:
        """전송한 명령을 인터페이스에 표시"""
        import time
        
        # 통계 업데이트
        self.stats['tx_packets'] += 1
        self.stats['tx_bytes'] += len(command.encode('utf-8', errors='ignore'))
        self.stats['last_tx_time'] = time.time()
        
        # 캡처
        if self.capture_enabled:
            self.captured_data.append({
                'time': datetime.now(),
                'direction': 'TX',
                'mcu_id': mcu_id,
                'data': command
            })
        
        # 로그 표시
        if self.show_hex:
            hex_data = ' '.join(f'{b:02X}' for b in command.encode('utf-8', errors='ignore'))
            self._add_log_message(f"TX-{mcu_id.upper()}", f"Command: {command} [HEX: {hex_data}]", self.COLORS['neon_gold'])
        else:
            self._add_log_message(f"TX-{mcu_id.upper()}", f"Command: {command}", self.COLORS['neon_gold'])
        
        # HEX 덤프
        self._add_hex_dump(command, f"TX-{mcu_id.upper()}")
        
        # 통계 표시 업데이트
        self._update_stats_display()
    
    def show_bluetooth_devices(self, devices: List[Dict[str, Any]]) -> None:
        """검색된 블루투스 장치 목록 표시"""
        if not self.device_listbox:
            return
        
        def update():
            self.device_listbox.delete(0, tk.END)
            if devices:
                for device in devices:
                    name = device.get("name", "Unknown Device")
                    address = device.get("address", "N/A")
                    self.device_listbox.insert(tk.END, f"  {name} [{address}]")
                self._add_log_message("SCAN", f"Found {len(devices)} device(s)", self.COLORS['neon_blue'])
            else:
                self._add_log_message("SCAN", "No devices found", self.COLORS['warning'])
        
        if self.root:
            self.root.after(0, update)
    
    def show_message(self, message: str, msg_type: str = "info") -> None:
        """메시지 표시"""
        if not self.root:
            return
        
        # 로그 레벨 필터링
        level_map = {
            "error": "ERROR",
            "warning": "WARNING",
            "info": "INFO"
        }
        msg_level = level_map.get(msg_type, "INFO")
        
        if self.log_level == "ERROR" and msg_level != "ERROR":
            return
        elif self.log_level == "WARNING" and msg_level not in ["ERROR", "WARNING"]:
            return
        elif self.log_level == "INFO" and msg_level not in ["ERROR", "WARNING", "INFO"]:
            return
        
        color_map = {
            "error": self.COLORS['error'],
            "warning": self.COLORS['warning'],
            "info": self.COLORS['neon_blue']
        }
        
        color = color_map.get(msg_type, self.COLORS['neon_blue'])
        
        # 에러 통계 업데이트
        if msg_type == "error":
            self.stats['errors'] += 1
            self._update_stats_display()
        
        self._add_log_message("SYSTEM", message, color)
        
        def show():
            if msg_type == "error":
                messagebox.showerror("JARVIS Alert", message)
            elif msg_type == "warning":
                messagebox.showwarning("JARVIS Warning", message)
            else:
                messagebox.showinfo("JARVIS Info", message)
        
        self.root.after(0, show)
    
    def register_callback(self, event: str, callback: Callable) -> None:
        """이벤트 콜백 등록"""
        self.callbacks[event] = callback
    
    def run(self) -> None:
        """GUI 실행"""
        if self.root:
            self.root.mainloop()
    
    def close(self) -> None:
        """GUI 종료"""
        if self.root:
            try:
                self._add_log_message("JARVIS", "Shutting down...", self.COLORS['text_secondary'])
            except:
                pass
            
            # Toplevel 창인지 확인 (부모 창이 있는 경우)
            is_toplevel = isinstance(self.root, tk.Toplevel)
            
            if is_toplevel:
                # Toplevel 창은 destroy()만 호출 (quit()는 메인 루프를 종료시킬 수 있음)
                self.root.after(100, lambda: self.root.destroy())
            else:
                # 독립 창인 경우에만 quit() 호출
                self.root.after(100, lambda: self.root.quit())
                self.root.after(200, lambda: self.root.destroy())
    
    def _on_scan_devices(self) -> None:
        """장치 검색 버튼 클릭"""
        if "scan_bluetooth" in self.callbacks:
            self._add_log_message("SCAN", "Scanning for Bluetooth devices...", self.COLORS['neon_blue'])
            try:
                self.callbacks["scan_bluetooth"]()
            except Exception as e:
                self.show_message(f"Scan failed: {e}", "error")
    
    def _on_send_command_click(self) -> None:
        """명령 전송 버튼 클릭"""
        if not self.command_entry or not self.mcu_combobox:
            return
        
        command = self.command_entry.get().strip()
        mcu_id = self.mcu_combobox.get()
        
        if not command:
            self.show_message("Please enter a command.", "warning")
            return
        
        if not mcu_id:
            self.show_message("Please select a target MCU.", "warning")
            return
        
        if "send_command" in self.callbacks:
            try:
                self.callbacks["send_command"](mcu_id, command)
                self.command_entry.delete(0, tk.END)
            except Exception as e:
                self.show_message(f"Command failed: {e}", "error")
    
    def _on_refresh_status(self) -> None:
        """상태 새로고침 버튼 클릭"""
        if "refresh_status" in self.callbacks:
            self._add_log_message("SYSTEM", "Refreshing MCU status...", self.COLORS['neon_gold'])
            try:
                self.callbacks["refresh_status"]()
            except Exception as e:
                self.show_message(f"Refresh failed: {e}", "error")
    
    def _clear_log(self) -> None:
        """로그 지우기"""
        if self.data_log:
            self.data_log.config(state=tk.NORMAL)
            self.data_log.delete("1.0", tk.END)
            self._add_log_message("JARVIS", "Log cleared.", self.COLORS['text_secondary'])
            self.data_log.config(state=tk.DISABLED)
    
    def update_mcu_list(self, mcu_ids: List[str]) -> None:
        """MCU 목록 업데이트 (외부에서 호출)"""
        if self.mcu_combobox:
            def update():
                current = self.mcu_combobox.get()
                self.mcu_combobox['values'] = mcu_ids
                if current in mcu_ids:
                    self.mcu_combobox.set(current)
                elif mcu_ids:
                    self.mcu_combobox.set(mcu_ids[0])
                    self._add_log_message("SYSTEM", f"MCU list updated: {len(mcu_ids)} device(s)", 
                                         self.COLORS['neon_blue'])
            
            if self.root:
                self.root.after(0, update)
    
    def _create_debug_panel(self, parent):
        """디버그 패널 생성"""
        # 통계 패널
        stats_frame = self._create_jarvis_frame(parent, "COMMUNICATION STATS")
        stats_frame.grid(row=0, column=0, sticky=(tk.W, tk.E), pady=(0, 15))
        
        stats_inner = tk.Frame(stats_frame, bg=self.COLORS['bg_panel'])
        stats_inner.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        # 통계 항목들
        stats_items = [
            ("TX Packets:", "tx_packets", self.COLORS['neon_gold']),
            ("RX Packets:", "rx_packets", self.COLORS['success']),
            ("TX Bytes:", "tx_bytes", self.COLORS['neon_gold']),
            ("RX Bytes:", "rx_bytes", self.COLORS['success']),
            ("Errors:", "errors", self.COLORS['error']),
            ("Avg Latency:", "avg_latency", self.COLORS['neon_blue']),
        ]
        
        self.stats_labels = {}
        for i, (label_text, key, color) in enumerate(stats_items):
            row = i // 2
            col = (i % 2) * 2
            
            label = self._create_jarvis_label(
                stats_inner,
                label_text,
                font_size=9,
                color=self.COLORS['text_secondary']
            )
            label.grid(row=row, column=col, padx=(0, 5), pady=5, sticky=tk.W)
            
            value_label = self._create_jarvis_label(
                stats_inner,
                "0",
                font_size=9,
                color=color,
                bold=True
            )
            value_label.grid(row=row, column=col+1, padx=(0, 15), pady=5, sticky=tk.W)
            self.stats_labels[key] = value_label
        
        # 리셋 버튼
        reset_btn = self._create_jarvis_button(
            stats_inner,
            "RESET STATS",
            self._reset_stats,
            self.COLORS['text_secondary']
        )
        reset_btn.grid(row=len(stats_items)//2, column=0, columnspan=4, pady=(10, 0))
        
        # HEX 뷰어 패널
        hex_frame = self._create_jarvis_frame(parent, "HEX DUMP")
        hex_frame.grid(row=1, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        hex_frame.columnconfigure(0, weight=1)
        hex_frame.rowconfigure(0, weight=1)
        
        hex_inner = tk.Frame(hex_frame, bg=self.COLORS['bg_panel'])
        hex_inner.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        hex_inner.columnconfigure(0, weight=1)
        hex_inner.rowconfigure(0, weight=1)
        
        self.hex_viewer = scrolledtext.ScrolledText(
            hex_inner,
            bg=self.COLORS['bg_accent'],
            fg=self.COLORS['neon_blue'],
            insertbackground=self.COLORS['neon_blue'],
            font=('Consolas', 8),
            relief=tk.FLAT,
            borderwidth=0,
            wrap=tk.NONE,
            state=tk.DISABLED,
            height=15
        )
        self.hex_viewer.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        
        hex_btn_frame = tk.Frame(hex_inner, bg=self.COLORS['bg_panel'])
        hex_btn_frame.grid(row=1, column=0, pady=(10, 0))
        
        clear_hex_btn = self._create_jarvis_button(
            hex_btn_frame,
            "CLEAR HEX",
            self._clear_hex,
            self.COLORS['text_secondary']
        )
        clear_hex_btn.pack(side=tk.LEFT, padx=(0, 5))
        
        save_hex_btn = self._create_jarvis_button(
            hex_btn_frame,
            "SAVE HEX",
            self._save_hex,
            self.COLORS['neon_gold']
        )
        save_hex_btn.pack(side=tk.LEFT)
    
    def _on_log_level_change(self, event=None):
        """로그 레벨 변경"""
        self.log_level = self.log_level_var.get()
        self._add_log_message("DEBUG", f"Log level changed to {self.log_level}", 
                             self.COLORS['neon_blue'])
    
    def _on_hex_toggle(self):
        """HEX 표시 토글"""
        self.show_hex = self.hex_toggle_var.get()
        self._add_log_message("DEBUG", f"HEX mode: {'ON' if self.show_hex else 'OFF'}", 
                             self.COLORS['neon_blue'])
    
    def _on_capture_toggle(self):
        """캡처 토글"""
        self.capture_enabled = self.capture_toggle_var.get()
        if self.capture_enabled:
            self.captured_data = []
            self._add_log_message("DEBUG", "Data capture enabled", self.COLORS['success'])
        else:
            self._add_log_message("DEBUG", f"Data capture disabled ({len(self.captured_data)} items captured)", 
                                 self.COLORS['text_secondary'])
    
    def _reset_stats(self):
        """통계 리셋"""
        self.stats = {
            'tx_packets': 0,
            'rx_packets': 0,
            'tx_bytes': 0,
            'rx_bytes': 0,
            'errors': 0,
            'last_tx_time': None,
            'last_rx_time': None,
            'avg_latency': 0.0,
            'latency_samples': []
        }
        self._update_stats_display()
        self._add_log_message("DEBUG", "Statistics reset", self.COLORS['neon_blue'])
    
    def _update_stats_display(self):
        """통계 표시 업데이트"""
        if not self.root:
            return
        
        def update():
            if 'tx_packets' in self.stats_labels:
                self.stats_labels['tx_packets'].config(text=str(self.stats['tx_packets']))
            if 'rx_packets' in self.stats_labels:
                self.stats_labels['rx_packets'].config(text=str(self.stats['rx_packets']))
            if 'tx_bytes' in self.stats_labels:
                self.stats_labels['tx_bytes'].config(text=str(self.stats['tx_bytes']))
            if 'rx_bytes' in self.stats_labels:
                self.stats_labels['rx_bytes'].config(text=str(self.stats['rx_bytes']))
            if 'errors' in self.stats_labels:
                self.stats_labels['errors'].config(text=str(self.stats['errors']))
            if 'avg_latency' in self.stats_labels:
                latency_text = f"{self.stats['avg_latency']:.2f}ms" if self.stats['avg_latency'] > 0 else "N/A"
                self.stats_labels['avg_latency'].config(text=latency_text)
        
        if self.root:
            self.root.after(0, update)
    
    def _add_hex_dump(self, data: str, direction: str = "RX"):
        """HEX 덤프 추가"""
        if not self.hex_viewer:
            return
        
        try:
            # 문자열을 바이트로 변환
            if isinstance(data, str):
                data_bytes = data.encode('utf-8', errors='ignore')
            else:
                data_bytes = data
            
            # HEX 포맷팅
            hex_str = ' '.join(f'{b:02X}' for b in data_bytes)
            ascii_str = ''.join(chr(b) if 32 <= b < 127 else '.' for b in data_bytes)
            
            timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            hex_line = f"[{timestamp}] {direction}: {hex_str:48s} | {ascii_str}\n"
            
            def update():
                self.hex_viewer.config(state=tk.NORMAL)
                self.hex_viewer.insert(tk.END, hex_line)
                
                # 최대 라인 수 제한
                lines = self.hex_viewer.get("1.0", tk.END).split('\n')
                if len(lines) > 500:
                    self.hex_viewer.delete("1.0", f"{len(lines) - 500}.0")
                
                self.hex_viewer.see(tk.END)
                self.hex_viewer.config(state=tk.DISABLED)
            
            if self.root:
                self.root.after(0, update)
        except Exception as e:
            self._add_log_message("ERROR", f"Hex dump failed: {e}", self.COLORS['error'])
    
    def _clear_hex(self):
        """HEX 뷰어 지우기"""
        if self.hex_viewer:
            self.hex_viewer.config(state=tk.NORMAL)
            self.hex_viewer.delete("1.0", tk.END)
            self.hex_viewer.config(state=tk.DISABLED)
            self._add_log_message("DEBUG", "Hex dump cleared", self.COLORS['text_secondary'])
    
    def _save_log(self):
        """로그 저장"""
        try:
            from tkinter import filedialog
            filename = filedialog.asksaveasfilename(
                defaultextension=".log",
                filetypes=[("Log files", "*.log"), ("Text files", "*.txt"), ("All files", "*.*")]
            )
            if filename:
                with open(filename, 'w', encoding='utf-8') as f:
                    f.write(self.data_log.get("1.0", tk.END))
                self._add_log_message("SYSTEM", f"Log saved to {filename}", self.COLORS['success'])
        except Exception as e:
            self._add_log_message("ERROR", f"Save failed: {e}", self.COLORS['error'])
    
    def _save_hex(self):
        """HEX 덤프 저장"""
        try:
            from tkinter import filedialog
            filename = filedialog.asksaveasfilename(
                defaultextension=".hex",
                filetypes=[("Hex files", "*.hex"), ("Text files", "*.txt"), ("All files", "*.*")]
            )
            if filename:
                with open(filename, 'w', encoding='utf-8') as f:
                    f.write(self.hex_viewer.get("1.0", tk.END))
                self._add_log_message("SYSTEM", f"Hex dump saved to {filename}", self.COLORS['success'])
        except Exception as e:
            self._add_log_message("ERROR", f"Save failed: {e}", self.COLORS['error'])
    
    def _toggle_fullscreen(self, event=None):
        """전체 화면 토글"""
        if not self.root:
            return
        
        self.is_fullscreen = not self.is_fullscreen
        self.root.attributes('-fullscreen', self.is_fullscreen)
        
        if self.is_fullscreen:
            self._add_log_message("SYSTEM", "Fullscreen mode: ON (Press F11 or ESC to exit)", 
                                 self.COLORS['neon_gold'])
        else:
            self._add_log_message("SYSTEM", "Fullscreen mode: OFF", 
                                 self.COLORS['text_secondary'])
    
    def _exit_fullscreen(self, event=None):
        """전체 화면 해제"""
        if not self.root:
            return
        
        if self.is_fullscreen:
            self.is_fullscreen = False
            self.root.attributes('-fullscreen', False)
            self._add_log_message("SYSTEM", "Fullscreen mode: OFF", 
                                 self.COLORS['text_secondary'])
