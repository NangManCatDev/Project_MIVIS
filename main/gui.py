"""
JARVIS 메인 GUI - 대화형 음성 인터페이스
"""
import tkinter as tk
from tkinter import ttk, scrolledtext
from typing import Optional, Callable, Dict, Any
from datetime import datetime
import threading

from .voice_agent import DEFAULT_TTS_SYSTEM_PROMPT

# JARVIS 색상 팔레트
COLORS = {
    'bg_dark': '#0a0a0a',
    'bg_panel': '#1a1a2e',
    'bg_accent': '#16213e',
    'neon_blue': '#00d4ff',
    'neon_gold': '#ffd700',
    'neon_red': '#ff0040',
    'text_primary': '#e0e0e0',
    'text_secondary': '#a0a0a0',
    'success': '#00ff88',
    'warning': '#ffaa00',
    'error': '#ff0040',
}


class JarvisMainGUI:
    """JARVIS 메인 GUI - 대화형 인터페이스"""
    
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.root: Optional[tk.Tk] = None
        
        # 콜백 함수들
        self.callbacks: Dict[str, Callable] = {}
        
        # UI 컴포넌트
        self.conversation_log: Optional[scrolledtext.ScrolledText] = None
        self.status_label: Optional[tk.Label] = None
        self.voice_status_label: Optional[tk.Label] = None
        self.chat_input: Optional[tk.Entry] = None
        self.send_btn: Optional[tk.Button] = None

        # 상태
        self.is_listening = False
        self.is_thinking = False
    
    def initialize(self) -> bool:
        """GUI 초기화"""
        try:
            self.root = tk.Tk()
            self.root.title("JARVIS - Just A Rather Very Intelligent System")
            
            # 윈도우 크기 설정
            width = self.config.get("ui", {}).get("window_width", 1000)
            height = self.config.get("ui", {}).get("window_height", 700)
            
            # 화면 중앙에 배치
            screen_width = self.root.winfo_screenwidth()
            screen_height = self.root.winfo_screenheight()
            x = (screen_width - width) // 2
            y = (screen_height - height) // 2
            self.root.geometry(f"{width}x{height}+{x}+{y}")
            
            # 다크 테마 적용
            self.root.configure(bg=COLORS['bg_dark'])
            
            # ttk 스타일 설정
            self._setup_ttk_styles()
            
            # 종료 이벤트 처리
            self.root.protocol("WM_DELETE_WINDOW", self.close)
            
            return self.create_main_window()
        except Exception as e:
            print(f"GUI 초기화 실패: {e}")
            return False
    
    def create_main_window(self) -> bool:
        """메인 윈도우 생성"""
        try:
            # 메인 컨테이너
            main_container = tk.Frame(self.root, bg=COLORS['bg_dark'])
            main_container.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
            
            # 상단 헤더
            header = tk.Frame(main_container, bg=COLORS['bg_dark'])
            header.pack(fill=tk.X, pady=(0, 20))
            
            # 제목
            title = self._create_label(
                header,
                "JARVIS - Just A Rather Very Intelligent System",
                font_size=24,
                color=COLORS['neon_gold'],
                bold=True
            )
            title.pack(side=tk.LEFT)
            
            # 상태 표시
            status_frame = tk.Frame(header, bg=COLORS['bg_dark'])
            status_frame.pack(side=tk.RIGHT)
            
            self.status_label = self._create_label(
                status_frame,
                "● ONLINE",
                font_size=12,
                color=COLORS['success']
            )
            self.status_label.pack(side=tk.LEFT, padx=(0, 10))
            
            self.voice_status_label = self._create_label(
                status_frame,
                "○ 음성 대기 중",
                font_size=10,
                color=COLORS['text_secondary']
            )
            self.voice_status_label.pack(side=tk.LEFT)
            
            # 대화 영역
            conversation_frame = tk.Frame(main_container, bg=COLORS['bg_panel'], relief=tk.FLAT, borderwidth=2)
            conversation_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 20))
            
            # 대화 영역 제목
            conv_title = self._create_label(
                conversation_frame,
                "▶ CONVERSATION",
                font_size=12,
                color=COLORS['neon_gold'],
                bold=True
            )
            conv_title.pack(anchor='w', padx=15, pady=(15, 10))
            
            # 대화 로그
            log_inner = tk.Frame(conversation_frame, bg=COLORS['bg_panel'])
            log_inner.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))
            
            self.conversation_log = scrolledtext.ScrolledText(
                log_inner,
                bg=COLORS['bg_accent'],
                fg=COLORS['neon_blue'],
                insertbackground=COLORS['neon_blue'],
                font=('Consolas', 11),
                relief=tk.FLAT,
                borderwidth=0,
                wrap=tk.WORD,
                state=tk.DISABLED,
                height=20
            )
            self.conversation_log.pack(fill=tk.BOTH, expand=True)
            
            # 초기 메시지
            self._add_message("JARVIS", "안녕하세요. JARVIS입니다. 무엇을 도와드릴까요?", COLORS['neon_gold'])
            
            # 채팅 입력 영역
            chat_frame = tk.Frame(main_container, bg=COLORS['bg_panel'], relief=tk.FLAT)
            chat_frame.pack(fill=tk.X, pady=(0, 10))

            chat_inner = tk.Frame(chat_frame, bg=COLORS['bg_panel'])
            chat_inner.pack(fill=tk.X, padx=15, pady=10)

            self.chat_input = tk.Entry(
                chat_inner,
                bg=COLORS['bg_accent'],
                fg=COLORS['text_primary'],
                insertbackground=COLORS['neon_blue'],
                font=('Consolas', 11),
                relief=tk.FLAT,
                borderwidth=0,
            )
            self.chat_input.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8), ipady=6)
            def _on_enter_key(event):
                if event.widget.get().strip():
                    self._on_chat_send()
            self.chat_input.bind("<Return>", _on_enter_key)

            self.send_btn = tk.Button(
                chat_inner,
                text="전송",
                command=self._on_chat_send,
                bg=COLORS['neon_blue'],
                fg=COLORS['bg_dark'],
                activebackground=COLORS['bg_accent'],
                activeforeground=COLORS['neon_blue'],
                font=('Consolas', 11, 'bold'),
                relief=tk.FLAT,
                padx=18,
                pady=6,
                cursor='hand2'
            )
            self.send_btn.pack(side=tk.LEFT)

            # 컨트롤 패널
            control_frame = tk.Frame(main_container, bg=COLORS['bg_dark'])
            control_frame.pack(fill=tk.X)

            # 음성 인식 버튼
            self.listen_btn = self._create_button(
                control_frame,
                "🎤 음성 인식 시작",
                self._on_listen_click,
                COLORS['neon_blue']
            )
            self.listen_btn.pack(side=tk.LEFT, padx=(0, 10))

            # 대화 초기화 버튼
            reset_btn = self._create_button(
                control_frame,
                "🔄 대화 초기화",
                self._on_reset_click,
                COLORS['text_secondary']
            )
            self.reset_btn = reset_btn
            reset_btn.pack(side=tk.LEFT, padx=(0, 10))

            # BDI 디버그 버튼
            bdi_debug_btn = self._create_button(
                control_frame,
                "🧠 BDI 디버그",
                self._on_bdi_debug_click,
                COLORS['neon_gold']
            )
            bdi_debug_btn.pack(side=tk.LEFT, padx=(0, 10))

            # 설정 버튼
            settings_btn = self._create_button(
                control_frame,
                "⚙️ 설정",
                self._on_settings_click,
                COLORS['neon_gold']
            )
            settings_btn.pack(side=tk.LEFT)

            return True
        except Exception as e:
            print(f"메인 윈도우 생성 실패: {e}")
            return False
    
    def _create_label(self, parent, text: str, font_size: int = 12, 
                     color: str = None, bold: bool = False) -> tk.Label:
        """JARVIS 스타일 라벨 생성"""
        if color is None:
            color = COLORS['neon_blue']
        
        font_family = ('Consolas', 'Courier New', 'monospace')
        font_weight = 'bold' if bold else 'normal'
        
        return tk.Label(
            parent,
            text=text,
            bg=COLORS['bg_dark'],
            fg=color,
            font=(font_family, font_size, font_weight),
            anchor='w'
        )
    
    def _setup_ttk_styles(self):
        """ttk 스타일 설정"""
        style = ttk.Style()
        style.theme_use('clam')
        
        # Combobox 스타일
        style.configure('Jarvis.TCombobox',
                       fieldbackground=COLORS['bg_panel'],
                       background=COLORS['bg_panel'],
                       foreground=COLORS['neon_blue'],
                       borderwidth=0,
                       relief=tk.FLAT)
        style.map('Jarvis.TCombobox',
                 fieldbackground=[('readonly', COLORS['bg_panel'])],
                 selectbackground=[('readonly', COLORS['bg_accent'])],
                 selectforeground=[('readonly', COLORS['neon_blue'])])
    
    def _create_button(self, parent, text: str, command: Callable, 
                      color: str = None) -> tk.Button:
        """JARVIS 스타일 버튼 생성"""
        if color is None:
            color = COLORS['neon_blue']
        
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=COLORS['bg_panel'],
            fg=color,
            activebackground=COLORS['bg_accent'],
            activeforeground=color,
            font=('Consolas', 11, 'bold'),
            relief=tk.FLAT,
            borderwidth=2,
            padx=20,
            pady=12,
            cursor='hand2'
        )
        
        def on_enter(e):
            btn.config(bg=COLORS['bg_accent'], relief=tk.RAISED)
        def on_leave(e):
            btn.config(bg=COLORS['bg_panel'], relief=tk.FLAT)
        
        btn.bind("<Enter>", on_enter)
        btn.bind("<Leave>", on_leave)
        
        return btn
    
    def _add_message(self, speaker: str, message: str, color: str = None):
        """대화 메시지 추가"""
        if not self.conversation_log:
            return
        
        if color is None:
            color = COLORS['neon_blue'] if speaker == "JARVIS" else COLORS['text_primary']
        
        timestamp = datetime.now().strftime("%H:%M:%S")
        log_message = f"[{timestamp}] <{speaker}> {message}\n"
        
        def update():
            self.conversation_log.config(state=tk.NORMAL)
            self.conversation_log.insert(tk.END, log_message)
            
            # 색상 태그 적용
            start = self.conversation_log.index(tk.END + "-1c linestart")
            end = self.conversation_log.index(tk.END + "-1c lineend")
            tag_name = f"color_{len(self.conversation_log.get('1.0', tk.END))}"
            self.conversation_log.tag_add(tag_name, start, end)
            self.conversation_log.tag_config(tag_name, foreground=color)
            
            self.conversation_log.see(tk.END)
            self.conversation_log.config(state=tk.DISABLED)
        
        if self.root:
            self.root.after(0, update)
    
    def add_user_message(self, message: str):
        """사용자 메시지 추가"""
        self._add_message("USER", message, COLORS['success'])
    
    def add_jarvis_message(self, message: str):
        """JARVIS 메시지 추가"""
        self._add_message("JARVIS", message, COLORS['neon_gold'])
    
    def start_jarvis_message_streaming(self):
        """스트리밍 모드로 JARVIS 메시지 시작"""
        if not self.conversation_log:
            return
        
        timestamp = datetime.now().strftime("%H:%M:%S")
        log_message = f"[{timestamp}] <JARVIS> "
        
        def update():
            self.conversation_log.config(state=tk.NORMAL)
            self.conversation_log.insert(tk.END, log_message)
            
            # 색상 태그 적용
            start = self.conversation_log.index(tk.END + "-1c linestart")
            end = self.conversation_log.index(tk.END + "-1c lineend")
            tag_name = f"color_streaming"
            self.conversation_log.tag_add(tag_name, start, end)
            self.conversation_log.tag_config(tag_name, foreground=COLORS['neon_gold'])
            
            self.conversation_log.see(tk.END)
            self.conversation_log.config(state=tk.DISABLED)
        
        if self.root:
            self.root.after(0, update)
    
    def append_to_last_message(self, text: str):
        """마지막 메시지에 텍스트 추가 (스트리밍용)"""
        if not self.conversation_log:
            return
        
        def update():
            self.conversation_log.config(state=tk.NORMAL)
            self.conversation_log.insert(tk.END, text)
            
            # 마지막 라인의 색상 태그 업데이트
            last_line_start = self.conversation_log.index(tk.END + "-1c linestart")
            last_line_end = self.conversation_log.index(tk.END + "-1c")
            
            # 기존 태그 제거 후 재적용
            self.conversation_log.tag_remove("color_streaming", "1.0", tk.END)
            self.conversation_log.tag_add("color_streaming", last_line_start, last_line_end)
            self.conversation_log.tag_config("color_streaming", foreground=COLORS['neon_gold'])
            
            self.conversation_log.see(tk.END)
            self.conversation_log.config(state=tk.DISABLED)
        
        if self.root:
            self.root.after(0, update)
    
    def finish_last_message(self):
        """마지막 메시지 완료 (줄바꿈 추가)"""
        if not self.conversation_log:
            return
        
        def update():
            self.conversation_log.config(state=tk.NORMAL)
            self.conversation_log.insert(tk.END, "\n")
            self.conversation_log.config(state=tk.DISABLED)
        
        if self.root:
            self.root.after(0, update)
    
    def set_thinking(self, is_thinking: bool):
        """생각 중 상태 표시 및 채팅 입력 잠금"""
        self.is_thinking = is_thinking
        def update():
            if self.status_label:
                if is_thinking:
                    self.status_label.config(text="◐ THINKING...", fg=COLORS['warning'])
                else:
                    self.status_label.config(text="● ONLINE", fg=COLORS['success'])
            # 처리 중에는 채팅 입력 비활성화
            if self.chat_input:
                self.chat_input.config(
                    state=tk.DISABLED if is_thinking else tk.NORMAL,
                    fg=COLORS['text_secondary'] if is_thinking else COLORS['text_primary']
                )
            if self.send_btn:
                self.send_btn.config(
                    state=tk.DISABLED if is_thinking else tk.NORMAL,
                    bg=COLORS['bg_accent'] if is_thinking else COLORS['neon_blue'],
                    fg=COLORS['text_secondary'] if is_thinking else COLORS['bg_dark'],
                    cursor='arrow' if is_thinking else 'hand2'
                )
        if self.root:
            self.root.after(0, update)
    
    def set_listening(self, is_listening: bool):
        """음성 인식 상태 업데이트"""
        self.is_listening = is_listening
        if self.voice_status_label:
            def update():
                if is_listening:
                    self.voice_status_label.config(text="● 음성 인식 중...", fg=COLORS['neon_blue'])
                    self.listen_btn.config(text="⏹ 음성 인식 중지", fg=COLORS['neon_red'])
                else:
                    self.voice_status_label.config(text="○ 음성 대기 중", fg=COLORS['text_secondary'])
                    self.listen_btn.config(text="🎤 음성 인식 시작", fg=COLORS['neon_blue'])
            self.root.after(0, update)
    
    def register_callback(self, event: str, callback: Callable):
        """이벤트 콜백 등록"""
        self.callbacks[event] = callback
    
    def _on_chat_send(self):
        """채팅 전송 버튼 / Enter 처리"""
        if not self.chat_input:
            return
        text = self.chat_input.get().strip()
        if not text:
            return
        self.chat_input.delete(0, tk.END)
        if "send_chat_message" in self.callbacks:
            self.callbacks["send_chat_message"](text)

    def _on_listen_click(self):
        """음성 인식 버튼 클릭"""
        if "toggle_listening" in self.callbacks:
            self.callbacks["toggle_listening"]()

    def _on_reset_click(self):
        """대화 초기화 버튼 클릭"""
        if "reset_conversation" in self.callbacks:
            self.callbacks["reset_conversation"]()
    
    def _on_bdi_debug_click(self):
        """BDI 디버그 버튼 클릭"""
        if "open_bdi_debug" in self.callbacks:
            self.callbacks["open_bdi_debug"]()
    
    def _on_settings_click(self):
        """설정 버튼 클릭"""
        if "open_settings" in self.callbacks:
            self.callbacks["open_settings"]()
    
    def clear_conversation(self):
        """대화 로그 지우기"""
        if self.conversation_log:
            def update():
                self.conversation_log.config(state=tk.NORMAL)
                self.conversation_log.delete("1.0", tk.END)
                self._add_message("JARVIS", "대화가 초기화되었습니다. 무엇을 도와드릴까요?", COLORS['neon_gold'])
                self.conversation_log.config(state=tk.DISABLED)
            self.root.after(0, update)
    
    def run(self):
        """GUI 실행"""
        if self.root:
            self.root.mainloop()
    
    def open_settings_window(self, current_config: Dict[str, Any], 
                            on_save: Callable[[Dict[str, Any]], None]):
        """설정 창 열기"""
        SettingsWindow(self.root, current_config, on_save)
    
    def close(self):
        """GUI 종료"""
        if self.root:
            self.root.quit()
            self.root.destroy()


class SettingsWindow:
    """설정 창"""
    
    def __init__(self, parent: tk.Tk, current_config: Dict[str, Any], 
                 on_save: Callable[[Dict[str, Any]], None]):
        self.parent = parent
        self.current_config = current_config.copy()
        self.on_save = on_save
        
        self.window = tk.Toplevel(parent)
        self.window.title("JARVIS 설정")
        self.window.configure(bg=COLORS['bg_dark'])
        
        # 윈도우 크기 및 위치
        self.window.geometry("600x800")
        # transient() 금지: 부모가 withdraw()된 상태면 자식도 숨겨짐
        self.window.grab_set()  # 모달 창
        
        # 화면 중앙에 배치
        self.window.update_idletasks()
        x = (self.window.winfo_screenwidth() // 2) - (600 // 2)
        y = (self.window.winfo_screenheight() // 2) - (800 // 2)
        self.window.geometry(f"600x800+{x}+{y}")
        
        self._create_settings_ui()
    
    def _create_settings_ui(self):
        """설정 UI 생성"""
        # 헤더
        header = tk.Frame(self.window, bg=COLORS['bg_dark'])
        header.pack(fill=tk.X, padx=20, pady=(20, 10))
        
        title = tk.Label(
            header,
            text="▶ SETTINGS",
            bg=COLORS['bg_dark'],
            fg=COLORS['neon_gold'],
            font=('Consolas', 16, 'bold'),
            anchor='w'
        )
        title.pack(side=tk.LEFT)
        
        # 메인 컨테이너
        main_frame = tk.Frame(self.window, bg=COLORS['bg_dark'])
        main_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=10)
        
        # 스크롤 가능한 프레임
        canvas = tk.Canvas(main_frame, bg=COLORS['bg_dark'], highlightthickness=0)
        scrollbar = tk.Scrollbar(main_frame, orient="vertical", command=canvas.yview)
        scrollable_frame = tk.Frame(canvas, bg=COLORS['bg_dark'])
        
        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )
        
        canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        
        # LLM 설정 섹션
        self._create_llm_section(scrollable_frame)
        
        # 시스템 프롬프트 설정 섹션
        self._create_prompt_section(scrollable_frame)
        
        # 음성 설정 섹션
        self._create_voice_section(scrollable_frame)
        
        # UI 설정 섹션
        self._create_ui_section(scrollable_frame)
        
        # 캘린더 설정 섹션
        self._create_calendar_section(scrollable_frame)
        
        # 네이버 API 설정 섹션
        self._create_naver_api_section(scrollable_frame)
        
        # 위치 설정 섹션
        self._create_location_section(scrollable_frame)
        
        # 버튼 프레임
        button_frame = tk.Frame(self.window, bg=COLORS['bg_dark'])
        button_frame.pack(fill=tk.X, padx=20, pady=(10, 20))
        
        # 저장 버튼
        save_btn = tk.Button(
            button_frame,
            text="저장",
            command=self._on_save,
            bg=COLORS['bg_panel'],
            fg=COLORS['success'],
            activebackground=COLORS['bg_accent'],
            activeforeground=COLORS['success'],
            font=('Consolas', 11, 'bold'),
            relief=tk.FLAT,
            padx=30,
            pady=10,
            cursor='hand2'
        )
        save_btn.pack(side=tk.LEFT, padx=(0, 10))
        
        # 취소 버튼
        cancel_btn = tk.Button(
            button_frame,
            text="취소",
            command=self._on_cancel,
            bg=COLORS['bg_panel'],
            fg=COLORS['text_secondary'],
            activebackground=COLORS['bg_accent'],
            activeforeground=COLORS['text_secondary'],
            font=('Consolas', 11, 'bold'),
            relief=tk.FLAT,
            padx=30,
            pady=10,
            cursor='hand2'
        )
        cancel_btn.pack(side=tk.LEFT)
    
    def _create_section_frame(self, parent, title: str) -> tk.Frame:
        """섹션 프레임 생성"""
        section = tk.Frame(parent, bg=COLORS['bg_panel'], relief=tk.FLAT, borderwidth=2)
        section.pack(fill=tk.X, pady=(0, 15))
        
        section_title = tk.Label(
            section,
            text=f"▶ {title}",
            bg=COLORS['bg_panel'],
            fg=COLORS['neon_gold'],
            font=('Consolas', 12, 'bold'),
            anchor='w'
        )
        section_title.pack(anchor='w', padx=15, pady=(15, 10))
        
        return section
    
    def _create_llm_section(self, parent):
        """LLM 설정 섹션"""
        section = self._create_section_frame(parent, "LLM 설정")
        inner = tk.Frame(section, bg=COLORS['bg_panel'])
        inner.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))
        
        llm_config = self.current_config.get("llm", {})
        
        # 각 제공자별 모델 목록
        self.model_lists = {
            "openai": [
                "gpt-4o",
                "gpt-4o-mini",
                "gpt-4-turbo",
                "gpt-4",
                "gpt-3.5-turbo"
            ],
            "anthropic": [
                "claude-3-5-sonnet-20241022",
                "claude-3-opus-20240229",
                "claude-3-sonnet-20240229",
                "claude-3-haiku-20240307"
            ]
        }
        
        # 프로바이더 선택
        provider_label = tk.Label(
            inner,
            text="프로바이더:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        provider_label.grid(row=0, column=0, sticky='w', pady=(0, 5))
        
        self.provider_var = tk.StringVar(value=llm_config.get("provider", "openai"))
        provider_combo = ttk.Combobox(
            inner,
            textvariable=self.provider_var,
            values=["openai", "anthropic"],
            state="readonly",
            width=20,
            font=('Consolas', 10),
            style='Jarvis.TCombobox'
        )
        provider_combo.grid(row=0, column=1, sticky='w', pady=(0, 15))
        
        # API 키
        api_key_label = tk.Label(
            inner,
            text="API 키:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        api_key_label.grid(row=1, column=0, sticky='w', pady=(0, 5))
        
        self.api_key_var = tk.StringVar(value=llm_config.get("api_key", ""))
        api_key_entry = tk.Entry(
            inner,
            textvariable=self.api_key_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 10),
            relief=tk.FLAT,
            borderwidth=2,
            show="*",
            width=40
        )
        api_key_entry.grid(row=1, column=1, sticky='ew', pady=(0, 15))
        
        # API 키 표시/숨김 토글
        show_key_btn = tk.Button(
            inner,
            text="👁",
            command=lambda: self._toggle_api_key_visibility(api_key_entry),
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            padx=5,
            pady=2
        )
        show_key_btn.grid(row=1, column=2, padx=(5, 0), pady=(0, 15))
        
        # 모델 선택
        model_label = tk.Label(
            inner,
            text="모델:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        model_label.grid(row=2, column=0, sticky='w', pady=(0, 5))
        
        # 현재 프로바이더에 맞는 모델 목록 가져오기
        current_provider = llm_config.get("provider", "openai")
        current_model = llm_config.get("model", "gpt-3.5-turbo")
        available_models = self.model_lists.get(current_provider, self.model_lists["openai"])
        
        # 현재 모델이 목록에 없으면 첫 번째 모델 사용
        if current_model not in available_models:
            current_model = available_models[0] if available_models else ""
        
        self.model_var = tk.StringVar(value=current_model)
        self.model_combo = ttk.Combobox(
            inner,
            textvariable=self.model_var,
            values=available_models,
            state="readonly",
            width=40,
            font=('Consolas', 10),
            style='Jarvis.TCombobox'
        )
        self.model_combo.grid(row=2, column=1, columnspan=2, sticky='ew', pady=(0, 15))
        
        # 프로바이더 변경 시 모델 목록 업데이트
        def on_provider_change(event=None):
            provider = self.provider_var.get()
            models = self.model_lists.get(provider, self.model_lists["openai"])
            self.model_combo['values'] = models
            
            # 현재 선택된 모델이 새 목록에 없으면 첫 번째 모델로 변경
            current = self.model_var.get()
            if current not in models:
                self.model_var.set(models[0] if models else "")
        
        provider_combo.bind('<<ComboboxSelected>>', on_provider_change)
        
        inner.columnconfigure(1, weight=1)
    
    def _create_prompt_section(self, parent):
        """시스템 프롬프트 설정 섹션"""
        from .prompt_manager import PromptManager
        
        section = self._create_section_frame(parent, "시스템 프롬프트")
        inner = tk.Frame(section, bg=COLORS['bg_panel'])
        inner.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))
        
        prompt_manager = PromptManager()
        prompts = prompt_manager.list_prompts()
        
        # 프롬프트 선택
        prompt_label = tk.Label(
            inner,
            text="프롬프트:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        prompt_label.grid(row=0, column=0, sticky='w', pady=(0, 5))
        
        # 프롬프트 목록
        prompt_names = [p["name"] for p in prompts] if prompts else ["default"]
        prompt_display_names = [p["display_name"] for p in prompts] if prompts else ["Default"]
        
        current_prompt = self.current_config.get("llm", {}).get("system_prompt", "default")
        if current_prompt not in prompt_names and prompt_names:
            current_prompt = prompt_names[0]
        
        self.prompt_var = tk.StringVar(value=current_prompt)
        prompt_combo = ttk.Combobox(
            inner,
            textvariable=self.prompt_var,
            values=prompt_names,
            state="readonly",
            width=30,
            font=('Consolas', 10),
            style='Jarvis.TCombobox'
        )
        prompt_combo.grid(row=0, column=1, sticky='ew', pady=(0, 10))
        
        # 프롬프트 미리보기
        preview_label = tk.Label(
            inner,
            text="미리보기:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        preview_label.grid(row=1, column=0, sticky='nw', pady=(0, 5))
        
        self.prompt_preview = scrolledtext.ScrolledText(
            inner,
            bg=COLORS['bg_accent'],
            fg=COLORS['text_secondary'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            borderwidth=0,
            wrap=tk.WORD,
            state=tk.DISABLED,
            height=6,
            width=50
        )
        self.prompt_preview.grid(row=1, column=1, sticky='ew', pady=(0, 15))
        
        # 프롬프트 변경 시 미리보기 업데이트
        def on_prompt_change(event=None):
            selected = self.prompt_var.get()
            content = prompt_manager.load_prompt(selected)
            if content:
                self.prompt_preview.config(state=tk.NORMAL)
                self.prompt_preview.delete("1.0", tk.END)
                self.prompt_preview.insert("1.0", content)
                self.prompt_preview.config(state=tk.DISABLED)
        
        prompt_combo.bind('<<ComboboxSelected>>', on_prompt_change)
        
        # 초기 미리보기 로드
        on_prompt_change()
        
        inner.columnconfigure(1, weight=1)
    
    def _create_voice_section(self, parent):
        """음성 설정 섹션"""
        section = self._create_section_frame(parent, "음성 설정")
        inner = tk.Frame(section, bg=COLORS['bg_panel'])
        inner.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))
        
        voice_config = self.current_config.get("voice", {})
        tts_config = self.current_config.get("tts", {})

        # TTS 출력 활성화
        self.tts_output_enabled_var = tk.BooleanVar(value=tts_config.get("enabled", True))
        tts_output_check = tk.Checkbutton(
            inner,
            text="TTS 출력 활성화 (AI 응답을 음성으로 읽기)",
            variable=self.tts_output_enabled_var,
            bg=COLORS['bg_panel'],
            fg=COLORS['success'],
            selectcolor=COLORS['bg_accent'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['success'],
            font=('Consolas', 10, 'bold'),
            anchor='w'
        )
        tts_output_check.pack(anchor='w', pady=(0, 15))

        # 구분선
        tk.Frame(inner, bg=COLORS['bg_accent'], height=1).pack(fill=tk.X, pady=(0, 15))

        # 음성 인식 활성화
        self.voice_enabled_var = tk.BooleanVar(value=voice_config.get("enabled", True))
        voice_check = tk.Checkbutton(
            inner,
            text="음성 인식 활성화",
            variable=self.voice_enabled_var,
            bg=COLORS['bg_panel'],
            fg=COLORS['neon_blue'],
            selectcolor=COLORS['bg_accent'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 10),
            anchor='w'
        )
        voice_check.pack(anchor='w', pady=(0, 10))
        
        # 언어 설정
        language_label = tk.Label(
            inner,
            text="언어:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        language_label.pack(anchor='w', pady=(0, 5))
        
        self.language_var = tk.StringVar(value=voice_config.get("language", "ko-KR"))
        language_combo = ttk.Combobox(
            inner,
            textvariable=self.language_var,
            values=["ko-KR", "en-US", "ja-JP", "zh-CN"],
            state="readonly",
            width=20,
            font=('Consolas', 10),
            style='Jarvis.TCombobox'
        )
        language_combo.pack(anchor='w', pady=(0, 15))
        
        # TTS 타입 선택
        tts_type_label = tk.Label(
            inner,
            text="TTS 엔진:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        tts_type_label.pack(anchor='w', pady=(0, 5))
        
        self.tts_type_var = tk.StringVar(value=tts_config.get("type", "pyttsx3"))
        tts_type_combo = ttk.Combobox(
            inner,
            textvariable=self.tts_type_var,
            values=["pyttsx3", "gpt-sovits"],
            state="readonly",
            width=20,
            font=('Consolas', 10),
            style='Jarvis.TCombobox'
        )
        tts_type_combo.pack(anchor='w', pady=(0, 10))
        
        # TTS 모델 선택 (GPT-SoVITS일 때만 표시)
        from .voice import scan_tts_models
        from pathlib import Path
        
        tts_models = scan_tts_models()
        model_names = [m["name"] for m in tts_models]
        model_paths = {m["name"]: m["path"] for m in tts_models}
        
        tts_model_label = tk.Label(
            inner,
            text="TTS 모델:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        tts_model_label.pack(anchor='w', pady=(0, 5))
        
        current_model_path = tts_config.get("model_path", "")
        current_model_name = None
        if current_model_path:
            # 경로에서 모델명 추출
            path_parts = Path(current_model_path).parts
            if "TTS_Models" in path_parts:
                idx = path_parts.index("TTS_Models")
                if idx + 1 < len(path_parts):
                    current_model_name = path_parts[idx + 1]
        
        # 현재 모델이 목록에 없으면 첫 번째 모델 사용
        if current_model_name not in model_names and model_names:
            current_model_name = model_names[0]
        elif not model_names:
            current_model_name = ""
        
        self.tts_model_var = tk.StringVar(value=current_model_name if current_model_name else "")
        self.tts_model_combo = ttk.Combobox(
            inner,
            textvariable=self.tts_model_var,
            values=model_names,
            state="readonly" if model_names else "disabled",
            width=30,
            font=('Consolas', 10),
            style='Jarvis.TCombobox'
        )
        self.tts_model_combo.pack(anchor='w', pady=(0, 15))

        # 음성 에이전트 (GPT-SoVITS 전용)
        # 화면에는 한국어 답변을 표시하고, 음성은 별도 '음성 에이전트'가 아래 'TTS 시스템
        # 프롬프트'의 캐릭터로 일본어 대사를 따로 생성해 발화한다(한국어는 발화하지 않음).
        self.tts_voice_agent_var = tk.BooleanVar(
            value=tts_config.get("voice_agent", tts_config.get("speak_in_japanese", False))
        )
        self.tts_voice_agent_check = tk.Checkbutton(
            inner,
            text="음성 에이전트 (화면=한국어, 음성=캐릭터 일본어 대사)",
            variable=self.tts_voice_agent_var,
            bg=COLORS['bg_panel'],
            fg=COLORS['neon_blue'],
            selectcolor=COLORS['bg_accent'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 10),
            anchor='w'
        )
        self.tts_voice_agent_check.pack(anchor='w', pady=(0, 10))

        # TTS 시스템 프롬프트 (음성 에이전트가 쓰는 캐릭터/지시 프롬프트 — 사용자가 편집)
        tts_prompt_label = tk.Label(
            inner,
            text="TTS 시스템 프롬프트:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        tts_prompt_label.pack(anchor='w', pady=(0, 5))
        self.tts_prompt_text = scrolledtext.ScrolledText(
            inner,
            height=7,
            wrap=tk.WORD,
            bg=COLORS['bg_accent'],
            fg=COLORS['text_primary'],
            insertbackground=COLORS['text_primary'],
            font=('Consolas', 9),
            relief=tk.FLAT
        )
        self.tts_prompt_text.pack(fill=tk.X, pady=(0, 15))
        _tts_sp = tts_config.get("system_prompt", "")
        self.tts_prompt_text.insert(
            "1.0", _tts_sp if (isinstance(_tts_sp, str) and _tts_sp.strip()) else DEFAULT_TTS_SYSTEM_PROMPT
        )

        # TTS 타입 변경 시 모델 선택 / 음성 에이전트 활성화·비활성화
        def on_tts_type_change(event=None):
            is_sovits = self.tts_type_var.get() == "gpt-sovits"
            if is_sovits:
                self.tts_model_combo.config(state="readonly" if model_names else "disabled")
            else:
                self.tts_model_combo.config(state="disabled")
            # 음성 에이전트(일본어 발화)는 GPT-SoVITS 일 때만 의미가 있다.
            self.tts_voice_agent_check.config(state="normal" if is_sovits else "disabled")

        tts_type_combo.bind('<<ComboboxSelected>>', on_tts_type_change)
        
        # 모델 경로 저장용
        self._tts_model_paths = model_paths
        
        # 초기 상태 설정
        on_tts_type_change()
        
        # TTS 테스트 섹션
        test_separator = tk.Frame(inner, bg=COLORS['bg_accent'], height=1)
        test_separator.pack(fill=tk.X, pady=(10, 10))
        
        test_label = tk.Label(
            inner,
            text="TTS 테스트:",
            bg=COLORS['bg_panel'],
            fg=COLORS['neon_gold'],
            font=('Consolas', 10, 'bold'),
            anchor='w'
        )
        test_label.pack(anchor='w', pady=(0, 5))
        
        # 테스트 텍스트 입력
        test_text_frame = tk.Frame(inner, bg=COLORS['bg_panel'])
        test_text_frame.pack(fill=tk.X, pady=(0, 5))
        
        self.test_text_var = tk.StringVar(value="안녕하세요! TTS 테스트입니다.")
        test_text_entry = tk.Entry(
            test_text_frame,
            textvariable=self.test_text_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 10),
            relief=tk.FLAT,
            borderwidth=2,
            width=40
        )
        test_text_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        
        # 테스트 재생 버튼
        test_btn = tk.Button(
            test_text_frame,
            text="▶ 재생",
            command=self._test_tts,
            bg=COLORS['bg_accent'],
            fg=COLORS['success'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['success'],
            font=('Consolas', 9, 'bold'),
            relief=tk.FLAT,
            padx=15,
            pady=5,
            cursor='hand2'
        )
        test_btn.pack(side=tk.LEFT)
        
        # 테스트 상태 라벨
        self.test_status_label = tk.Label(
            inner,
            text="",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_secondary'],
            font=('Consolas', 9),
            anchor='w'
        )
        self.test_status_label.pack(anchor='w', pady=(5, 0))
    
    def _create_ui_section(self, parent):
        """UI 설정 섹션"""
        section = self._create_section_frame(parent, "UI 설정")
        inner = tk.Frame(section, bg=COLORS['bg_panel'])
        inner.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))

        ui_config = self.current_config.get("ui", {})

        # 윈도우 너비
        width_label = tk.Label(
            inner,
            text="윈도우 너비:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        width_label.grid(row=0, column=0, sticky='w', pady=(0, 5))

        self.width_var = tk.StringVar(value=str(ui_config.get("window_width", 1000)))
        width_entry = tk.Entry(
            inner,
            textvariable=self.width_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 10),
            relief=tk.FLAT,
            borderwidth=2,
            width=15
        )
        width_entry.grid(row=0, column=1, sticky='w', pady=(0, 15))

        # 윈도우 높이
        height_label = tk.Label(
            inner,
            text="윈도우 높이:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        height_label.grid(row=1, column=0, sticky='w', pady=(0, 5))

        self.height_var = tk.StringVar(value=str(ui_config.get("window_height", 700)))
        height_entry = tk.Entry(
            inner,
            textvariable=self.height_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 10),
            relief=tk.FLAT,
            borderwidth=2,
            width=15
        )
        height_entry.grid(row=1, column=1, sticky='w', pady=(0, 15))

        # ── 디스플레이 배치 ─────────────────────────────────────────
        # 연결된 모니터 enumerate (webview.screens 사용 — pywebview 가 부모 process 에 이미 임포트됨)
        try:
            import webview as _webview
            screens = list(_webview.screens)
        except Exception:
            screens = []

        if screens:
            display_values = [
                f"디스플레이 {i+1} ({s.width}×{s.height})"
                + (" — 주" if i == 0 else "")
                for i, s in enumerate(screens)
            ]
        else:
            display_values = ["디스플레이 1 (감지 실패 — 주)"]

        def _clamp(idx: int) -> int:
            if not display_values:
                return 0
            return max(0, min(idx, len(display_values) - 1))

        # 메인 UI 디스플레이
        main_disp_label = tk.Label(
            inner,
            text="메인 UI 디스플레이:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        main_disp_label.grid(row=2, column=0, sticky='w', pady=(0, 5))

        self.main_display_var = tk.StringVar()
        self.main_display_combo = ttk.Combobox(
            inner,
            textvariable=self.main_display_var,
            values=display_values,
            state="readonly",
            width=32,
            font=('Consolas', 10),
            style='Jarvis.TCombobox'
        )
        self.main_display_combo.grid(row=2, column=1, sticky='w', pady=(0, 8))
        self.main_display_combo.current(_clamp(int(ui_config.get("main_display", 0))))

        # 보조 UI 디스플레이 (visualize_screen)
        vs_disp_label = tk.Label(
            inner,
            text="보조 UI 디스플레이:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        vs_disp_label.grid(row=3, column=0, sticky='w', pady=(0, 5))

        self.visualize_display_var = tk.StringVar()
        self.visualize_display_combo = ttk.Combobox(
            inner,
            textvariable=self.visualize_display_var,
            values=display_values,
            state="readonly",
            width=32,
            font=('Consolas', 10),
            style='Jarvis.TCombobox'
        )
        self.visualize_display_combo.grid(row=3, column=1, sticky='w', pady=(0, 5))
        # 기본값: 모니터 2개 이상이면 두 번째, 아니면 첫 번째
        default_vs = 1 if len(display_values) > 1 else 0
        self.visualize_display_combo.current(_clamp(int(ui_config.get("visualize_display", default_vs))))

        hint_label = tk.Label(
            inner,
            text="※ 디스플레이 변경은 다음 실행부터 적용됩니다.",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_secondary'],
            font=('Consolas', 8),
            anchor='w'
        )
        hint_label.grid(row=4, column=0, columnspan=2, sticky='w', pady=(0, 10))

    def _create_calendar_section(self, parent):
        """캘린더 설정 섹션"""
        section = self._create_section_frame(parent, "구글 캘린더 설정")
        inner = tk.Frame(section, bg=COLORS['bg_panel'])
        inner.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))
        
        calendar_config = self.current_config.get("calendar", {})
        
        # 안내 메시지 (상단에 배치)
        info_frame = tk.Frame(inner, bg=COLORS['bg_accent'], relief=tk.FLAT, borderwidth=1)
        info_frame.grid(row=0, column=0, columnspan=3, sticky='ew', pady=(0, 15))
        
        info_text = "구글 캘린더를 사용하려면 구글 계정 인증이 필요합니다.\n아래 '인증 시작' 버튼을 클릭하여 인증을 진행하세요."
        info_label = tk.Label(
            info_frame,
            text=info_text,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_gold'],
            font=('Consolas', 9),
            anchor='w',
            justify=tk.LEFT,
            padx=10,
            pady=8
        )
        info_label.pack(anchor='w', padx=5, pady=5)
        
        # 캘린더 활성화
        self.calendar_enabled_var = tk.BooleanVar(value=calendar_config.get("enabled", False))
        calendar_check = tk.Checkbutton(
            inner,
            text="구글 캘린더 사용",
            variable=self.calendar_enabled_var,
            bg=COLORS['bg_panel'],
            fg=COLORS['neon_blue'],
            selectcolor=COLORS['bg_accent'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 10, 'bold'),
            anchor='w'
        )
        calendar_check.grid(row=1, column=0, columnspan=3, sticky='w', pady=(0, 10))
        
        # 인증 상태 표시
        from pathlib import Path
        credentials_file = calendar_config.get("credentials_file", "credentials.json")
        token_file = calendar_config.get("token_file", "token.json")
        
        credentials_exists = Path(credentials_file).exists()
        token_exists = Path(token_file).exists()
        
        # token.json이 있으면 자동으로 캘린더 활성화 (인증 완료 상태)
        if token_exists and credentials_exists and not calendar_config.get("enabled", False):
            # 자동으로 체크박스 활성화 (사용자가 수동으로 체크하지 않아도)
            self.calendar_enabled_var.set(True)
        
        auth_status_frame = tk.Frame(inner, bg=COLORS['bg_panel'])
        auth_status_frame.grid(row=2, column=0, columnspan=3, sticky='ew', pady=(0, 15))
        
        if credentials_exists and token_exists:
            status_text = "✓ 인증 완료"
            status_color = COLORS['success']
        elif credentials_exists:
            status_text = "⚠ 인증 파일 있음 (인증 필요)"
            status_color = COLORS['warning']
        else:
            status_text = "✗ 인증 필요"
            status_color = COLORS['error']
        
        status_label = tk.Label(
            auth_status_frame,
            text=status_text,
            bg=COLORS['bg_panel'],
            fg=status_color,
            font=('Consolas', 10, 'bold'),
            anchor='w'
        )
        status_label.pack(side=tk.LEFT, padx=(0, 10))
        
        # 인증 시작 버튼
        def start_auth():
            """인증 시작"""
            credentials_file = self.credentials_file_var.get()
            token_file = self.token_file_var.get()
            
            # credentials 파일 확인
            from pathlib import Path
            if not Path(credentials_file).exists():
                # 더 친절한 안내 창 표시
                self._show_credentials_guide(credentials_file)
                return
            
            # 인증 시도
            try:
                status_label.config(text="인증 중...", fg=COLORS['neon_blue'])
                self.window.update()
                
                from .calendar_client import GoogleCalendarClient
                client = GoogleCalendarClient(credentials_file, token_file)
                if client.initialize():
                    status_label.config(text="✓ 인증 완료", fg=COLORS['success'])
                    # 인증 성공 시 자동으로 체크박스 활성화
                    self.calendar_enabled_var.set(True)
                    import tkinter.messagebox as messagebox
                    messagebox.showinfo("인증 성공", "구글 캘린더 인증이 완료되었습니다!\n'구글 캘린더 사용'이 자동으로 활성화되었습니다.\n설정을 저장하면 다음 실행 시 자동으로 로드됩니다.")
                else:
                    status_label.config(text="✗ 인증 실패", fg=COLORS['error'])
                    import tkinter.messagebox as messagebox
                    messagebox.showerror("인증 실패", "인증에 실패했습니다.\n인증 파일을 확인해주세요.")
            except Exception as e:
                import tkinter.messagebox as messagebox
                error_msg = str(e)
                if "credentials" in error_msg.lower() or "인증" in error_msg:
                    messagebox.showerror("인증 오류", f"인증 중 오류가 발생했습니다:\n\n{error_msg}\n\n인증 파일을 확인해주세요.")
                else:
                    messagebox.showerror("인증 오류", f"인증 중 오류가 발생했습니다:\n\n{error_msg}")
                status_label.config(text="✗ 인증 오류", fg=COLORS['error'])
        
        auth_btn = tk.Button(
            auth_status_frame,
            text="🔐 인증 시작",
            command=start_auth,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 10, 'bold'),
            relief=tk.FLAT,
            padx=15,
            pady=8,
            cursor='hand2'
        )
        auth_btn.pack(side=tk.LEFT)
        
        # 구분선
        separator = tk.Frame(inner, bg=COLORS['bg_accent'], height=1)
        separator.grid(row=3, column=0, columnspan=3, sticky='ew', pady=(10, 15))
        
        # 고급 설정 (접을 수 있게)
        advanced_frame = tk.Frame(inner, bg=COLORS['bg_panel'])
        advanced_frame.grid(row=4, column=0, columnspan=3, sticky='ew', pady=(0, 10))
        
        self.advanced_expanded = tk.BooleanVar(value=False)
        advanced_toggle = tk.Checkbutton(
            advanced_frame,
            text="고급 설정 보기",
            variable=self.advanced_expanded,
            bg=COLORS['bg_panel'],
            fg=COLORS['text_secondary'],
            selectcolor=COLORS['bg_accent'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['text_secondary'],
            font=('Consolas', 9),
            anchor='w',
            command=lambda: self._toggle_advanced_calendar_settings(advanced_settings_frame)
        )
        advanced_toggle.pack(anchor='w')
        
        # 고급 설정 프레임
        advanced_settings_frame = tk.Frame(inner, bg=COLORS['bg_panel'])
        advanced_settings_frame.grid(row=5, column=0, columnspan=3, sticky='ew', pady=(0, 10))
        
        # 인증 파일 경로 (고급)
        credentials_label = tk.Label(
            advanced_settings_frame,
            text="인증 파일 경로:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 9),
            anchor='w'
        )
        credentials_label.grid(row=0, column=0, sticky='w', pady=(0, 5))
        
        self.credentials_file_var = tk.StringVar(value=credentials_file)
        credentials_entry = tk.Entry(
            advanced_settings_frame,
            textvariable=self.credentials_file_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            borderwidth=2,
            width=35
        )
        credentials_entry.grid(row=0, column=1, sticky='ew', pady=(0, 5))
        
        # 파일 선택 버튼
        from tkinter import filedialog
        def browse_credentials_file():
            filename = filedialog.askopenfilename(
                title="인증 파일 선택 (credentials.json)",
                filetypes=[("JSON files", "*.json"), ("All files", "*.*")]
            )
            if filename:
                self.credentials_file_var.set(filename)
        
        browse_btn = tk.Button(
            advanced_settings_frame,
            text="찾아보기",
            command=browse_credentials_file,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 8),
            relief=tk.FLAT,
            padx=8,
            pady=4,
            cursor='hand2'
        )
        browse_btn.grid(row=0, column=2, padx=(5, 0), pady=(0, 5))
        
        # 토큰 파일 경로 (고급)
        token_label = tk.Label(
            advanced_settings_frame,
            text="토큰 저장 경로:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 9),
            anchor='w'
        )
        token_label.grid(row=1, column=0, sticky='w', pady=(0, 5))
        
        self.token_file_var = tk.StringVar(value=token_file)
        token_entry = tk.Entry(
            advanced_settings_frame,
            textvariable=self.token_file_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            borderwidth=2,
            width=35
        )
        token_entry.grid(row=1, column=1, sticky='ew', pady=(0, 10))
        
        # 업데이트 주기
        update_interval_label = tk.Label(
            advanced_settings_frame,
            text="일정 자동 업데이트 주기 (분):",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 9),
            anchor='w'
        )
        update_interval_label.grid(row=2, column=0, sticky='w', pady=(0, 5))
        
        self.update_interval_var = tk.StringVar(value=str(calendar_config.get("update_interval_minutes", 5)))
        update_interval_entry = tk.Entry(
            advanced_settings_frame,
            textvariable=self.update_interval_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            borderwidth=2,
            width=15
        )
        update_interval_entry.grid(row=2, column=1, sticky='w', pady=(0, 0))
        
        # 설명 텍스트
        help_text = "• 인증 파일: Google Cloud Console에서 다운로드한 OAuth 2.0 클라이언트 ID 파일\n"
        help_text += "• 토큰 파일: 인증 후 자동으로 생성되는 파일 (기본값 사용 권장)\n"
        help_text += "• 업데이트 주기: 캘린더 일정을 자동으로 새로고침하는 간격"
        help_label = tk.Label(
            advanced_settings_frame,
            text=help_text,
            bg=COLORS['bg_panel'],
            fg=COLORS['text_secondary'],
            font=('Consolas', 8),
            anchor='w',
            justify=tk.LEFT
        )
        help_label.grid(row=3, column=0, columnspan=3, sticky='w', pady=(10, 0))
        
        # 초기 상태: 고급 설정 숨김
        advanced_settings_frame.grid_remove()
        
        inner.columnconfigure(1, weight=1)
        advanced_settings_frame.columnconfigure(1, weight=1)
    
    def _create_naver_api_section(self, parent):
        """네이버 API 설정 섹션"""
        section = self._create_section_frame(parent, "네이버 지도 API 설정")
        inner = tk.Frame(section, bg=COLORS['bg_panel'])
        inner.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))
        
        naver_config = self.current_config.get("naver", {})
        
        # 안내 메시지
        info_frame = tk.Frame(inner, bg=COLORS['bg_accent'], relief=tk.FLAT, borderwidth=1)
        info_frame.grid(row=0, column=0, columnspan=3, sticky='ew', pady=(0, 15))
        
        info_text = "네이버 지도 API를 사용하려면 네이버 클라우드 플랫폼에서 API 키를 발급받아야 합니다."
        info_label = tk.Label(
            info_frame,
            text=info_text,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_gold'],
            font=('Consolas', 9),
            anchor='w',
            justify=tk.LEFT,
            padx=10,
            pady=8
        )
        info_label.pack(anchor='w', padx=5, pady=5)
        
        # 네이버 API 활성화
        self.naver_enabled_var = tk.BooleanVar(value=naver_config.get("enabled", False))
        naver_check = tk.Checkbutton(
            inner,
            text="네이버 지도 API 사용",
            variable=self.naver_enabled_var,
            bg=COLORS['bg_panel'],
            fg=COLORS['neon_blue'],
            selectcolor=COLORS['bg_accent'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 10, 'bold'),
            anchor='w'
        )
        naver_check.grid(row=1, column=0, columnspan=3, sticky='w', pady=(0, 10))
        
        # Client ID
        client_id_label = tk.Label(
            inner,
            text="Client ID:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        client_id_label.grid(row=2, column=0, sticky='w', pady=(0, 5))
        
        self.naver_client_id_var = tk.StringVar(value=naver_config.get("client_id", ""))
        client_id_entry = tk.Entry(
            inner,
            textvariable=self.naver_client_id_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 10),
            relief=tk.FLAT,
            borderwidth=2,
            show="*",
            width=40
        )
        client_id_entry.grid(row=2, column=1, sticky='ew', pady=(0, 5))
        
        show_id_btn = tk.Button(
            inner,
            text="👁",
            command=lambda: self._toggle_api_key_visibility(client_id_entry),
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            padx=5,
            pady=2
        )
        show_id_btn.grid(row=2, column=2, padx=(5, 0), pady=(0, 5))
        
        # Client Secret
        client_secret_label = tk.Label(
            inner,
            text="Client Secret:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        )
        client_secret_label.grid(row=3, column=0, sticky='w', pady=(0, 10))
        
        self.naver_client_secret_var = tk.StringVar(value=naver_config.get("client_secret", ""))
        client_secret_entry = tk.Entry(
            inner,
            textvariable=self.naver_client_secret_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 10),
            relief=tk.FLAT,
            borderwidth=2,
            show="*",
            width=40
        )
        client_secret_entry.grid(row=3, column=1, sticky='ew', pady=(0, 10))
        
        show_secret_btn = tk.Button(
            inner,
            text="👁",
            command=lambda: self._toggle_api_key_visibility(client_secret_entry),
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            padx=5,
            pady=2
        )
        show_secret_btn.grid(row=3, column=2, padx=(5, 0), pady=(0, 10))
        
        # 가이드 링크
        import webbrowser
        guide_btn = tk.Button(
            inner,
            text="📚 네이버 클라우드 플랫폼 가이드",
            command=lambda: webbrowser.open("https://www.ncloud.com/product/applicationService/maps"),
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            padx=10,
            pady=5,
            cursor='hand2'
        )
        guide_btn.grid(row=4, column=0, columnspan=3, sticky='w', pady=(0, 15))
        
        # 구분선
        separator = tk.Frame(inner, bg=COLORS['bg_accent'], height=1)
        separator.grid(row=5, column=0, columnspan=3, sticky='ew', pady=(0, 15))
        
        # 네이버 검색 API 설정 (Local Search용)
        search_config = self.current_config.get("naver_search", {})
        
        search_info_label = tk.Label(
            inner,
            text="네이버 검색 API (Local Search용 - 선택사항)",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_secondary'],
            font=('Consolas', 9, 'bold'),
            anchor='w'
        )
        search_info_label.grid(row=6, column=0, columnspan=3, sticky='w', pady=(0, 10))
        
        # 검색 API 활성화
        self.search_enabled_var = tk.BooleanVar(value=search_config.get("enabled", True))
        search_check = tk.Checkbutton(
            inner,
            text="네이버 검색 API 사용 (POI 검색 성능 향상)",
            variable=self.search_enabled_var,
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            selectcolor=COLORS['bg_accent'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['text_primary'],
            font=('Consolas', 9),
            anchor='w'
        )
        search_check.grid(row=7, column=0, columnspan=3, sticky='w', pady=(0, 10))
        
        # 검색 API Client ID
        search_client_id_label = tk.Label(
            inner,
            text="검색 API Client ID:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 9),
            anchor='w'
        )
        search_client_id_label.grid(row=8, column=0, sticky='w', pady=(0, 5))
        
        self.search_client_id_var = tk.StringVar(value=search_config.get("client_id", ""))
        search_client_id_entry = tk.Entry(
            inner,
            textvariable=self.search_client_id_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            borderwidth=2,
            show="*",
            width=40
        )
        search_client_id_entry.grid(row=8, column=1, sticky='ew', pady=(0, 5))
        
        show_search_id_btn = tk.Button(
            inner,
            text="👁",
            command=lambda: self._toggle_api_key_visibility(search_client_id_entry),
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            font=('Consolas', 8),
            relief=tk.FLAT,
            padx=5,
            pady=2
        )
        show_search_id_btn.grid(row=8, column=2, padx=(5, 0), pady=(0, 5))
        
        # 검색 API Client Secret
        search_client_secret_label = tk.Label(
            inner,
            text="검색 API Client Secret:",
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 9),
            anchor='w'
        )
        search_client_secret_label.grid(row=9, column=0, sticky='w', pady=(0, 10))
        
        self.search_client_secret_var = tk.StringVar(value=search_config.get("client_secret", ""))
        search_client_secret_entry = tk.Entry(
            inner,
            textvariable=self.search_client_secret_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 9),
            relief=tk.FLAT,
            borderwidth=2,
            show="*",
            width=40
        )
        search_client_secret_entry.grid(row=9, column=1, sticky='ew', pady=(0, 10))
        
        show_search_secret_btn = tk.Button(
            inner,
            text="👁",
            command=lambda: self._toggle_api_key_visibility(search_client_secret_entry),
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            font=('Consolas', 8),
            relief=tk.FLAT,
            padx=5,
            pady=2
        )
        show_search_secret_btn.grid(row=9, column=2, padx=(5, 0), pady=(0, 10))
        
        # 검색 API 가이드 링크
        search_guide_btn = tk.Button(
            inner,
            text="📚 네이버 개발자 센터 가이드",
            command=lambda: webbrowser.open("https://developers.naver.com/docs/serviceapi/search/local/local.md"),
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 8),
            relief=tk.FLAT,
            padx=10,
            pady=5,
            cursor='hand2'
        )
        search_guide_btn.grid(row=10, column=0, columnspan=3, sticky='w', pady=(0, 0))
        
        inner.columnconfigure(1, weight=1)
    
    def _open_map_picker(self, address_var, lat_var, lng_var, title="위치 선택"):
        """브라우저 Naver Maps에서 위치를 선택하고 address_var/lat_var/lng_var를 업데이트합니다."""
        import tkinter.messagebox as messagebox
        import threading

        naver_config = self.current_config.get("naver", {})
        ncp_client_id = naver_config.get("client_id", "")

        if not ncp_client_id:
            messagebox.showwarning(
                "설정 필요",
                "네이버 Maps API Client ID가 설정되지 않았습니다.\n설정에서 '네이버 Maps API' Client ID를 입력하세요."
            )
            return

        try:
            from .map_picker import open_map_picker
        except ImportError:
            messagebox.showerror("오류", "map_picker 모듈을 불러올 수 없습니다.")
            return

        # 현재 좌표를 지도 초기 중심으로 사용 (없으면 서울 시청)
        try:
            init_lat = lat_var.get() if lat_var.get() != 0.0 else 37.5665
            init_lng = lng_var.get() if lng_var.get() != 0.0 else 126.9780
        except Exception:
            init_lat, init_lng = 37.5665, 126.9780

        result_holder = {}

        def run_picker():
            lat, lng, address = open_map_picker(
                ncp_client_id=ncp_client_id,
                title=title,
                init_lat=init_lat,
                init_lng=init_lng,
            )
            result_holder['lat'] = lat
            result_holder['lng'] = lng
            result_holder['address'] = address

        def apply_result():
            lat = result_holder.get('lat')
            lng = result_holder.get('lng')
            address = result_holder.get('address', '')
            if lat is not None and lng is not None:
                address_var.set(address or f"{lat:.6f}, {lng:.6f}")
                lat_var.set(lat)
                lng_var.set(lng)

        thread = threading.Thread(target=run_picker, daemon=True)
        thread.start()

        # 브라우저가 열렸음을 안내
        messagebox.showinfo(
            "지도 선택",
            "브라우저에서 지도가 열립니다.\n위치를 클릭하거나 검색한 후 '선택 완료' 버튼을 누르세요.\n완료 후 이 창을 닫으세요."
        )

        # 스레드가 끝날 때까지 기다린 뒤 결과 적용
        self.window.after(500, lambda: self._wait_map_picker(thread, apply_result))

    def _wait_map_picker(self, thread, apply_result_fn, max_polls=600):
        """백그라운드 map_picker 스레드 완료를 폴링하며 결과를 적용합니다."""
        if not thread.is_alive():
            apply_result_fn()
            return
        if max_polls > 0:
            self.window.after(500, lambda: self._wait_map_picker(thread, apply_result_fn, max_polls - 1))

    def _create_location_row(self, parent, row, label_text, addr_var, lat_var, lng_var, map_title, pady=(0, 5)):
        """주소 입력 + 지도 선택 버튼 한 줄을 생성하는 헬퍼"""
        tk.Label(
            parent,
            text=label_text,
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        ).grid(row=row, column=0, sticky='w', pady=pady)

        entry = tk.Entry(
            parent,
            textvariable=addr_var,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 10),
            relief=tk.FLAT,
            borderwidth=2
        )
        entry.grid(row=row, column=1, sticky='ew', pady=pady, padx=(0, 5))

        tk.Button(
            parent,
            text="지도",
            command=lambda: self._open_map_picker(addr_var, lat_var, lng_var, map_title),
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            font=('Consolas', 9, 'bold'),
            relief=tk.FLAT,
            padx=8
        ).grid(row=row, column=2, sticky='w', pady=pady)

    def _create_location_section(self, parent):
        """위치 설정 섹션"""
        section = self._create_section_frame(parent, "위치 서비스 설정")
        inner = tk.Frame(section, bg=COLORS['bg_panel'])
        inner.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))

        location_config = self.current_config.get("location", {})

        # 위치 서비스 활성화
        self.location_enabled_var = tk.BooleanVar(value=location_config.get("enabled", True))
        tk.Checkbutton(
            inner,
            text="위치 서비스 사용",
            variable=self.location_enabled_var,
            bg=COLORS['bg_panel'],
            fg=COLORS['neon_blue'],
            selectcolor=COLORS['bg_accent'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 10, 'bold'),
            anchor='w'
        ).grid(row=0, column=0, columnspan=3, sticky='w', pady=(0, 10))

        # GPS 사용 여부
        self.use_gps_var = tk.BooleanVar(value=location_config.get("use_gps", True))
        tk.Checkbutton(
            inner,
            text="GPS/IP 기반 위치 사용",
            variable=self.use_gps_var,
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            selectcolor=COLORS['bg_accent'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['text_primary'],
            font=('Consolas', 10),
            anchor='w'
        ).grid(row=1, column=0, columnspan=3, sticky='w', pady=(0, 10))

        # 좌표 저장용 숨김 변수
        self.home_lat_var = tk.DoubleVar(value=location_config.get("home_lat", 0.0))
        self.home_lng_var = tk.DoubleVar(value=location_config.get("home_lng", 0.0))
        self.work_lat_var = tk.DoubleVar(value=location_config.get("work_lat", 0.0))
        self.work_lng_var = tk.DoubleVar(value=location_config.get("work_lng", 0.0))
        self.default_lat_var = tk.DoubleVar(value=location_config.get("default_lat", 0.0))
        self.default_lng_var = tk.DoubleVar(value=location_config.get("default_lng", 0.0))

        # 기본 위치
        self.default_location_var = tk.StringVar(value=location_config.get("default_location", ""))
        self._create_location_row(inner, 2, "기본 위치:",
                                  self.default_location_var, self.default_lat_var, self.default_lng_var,
                                  "기본 위치 검색")

        # 집 위치
        self.home_location_var = tk.StringVar(value=location_config.get("home_location", ""))
        self._create_location_row(inner, 3, "집 위치:",
                                  self.home_location_var, self.home_lat_var, self.home_lng_var,
                                  "집 위치 검색")

        # 회사 위치
        self.work_location_var = tk.StringVar(value=location_config.get("work_location", ""))
        self._create_location_row(inner, 4, "회사 위치:",
                                  self.work_location_var, self.work_lat_var, self.work_lng_var,
                                  "회사 위치 검색", pady=(0, 10))

        inner.columnconfigure(1, weight=1)
    
    def _toggle_advanced_calendar_settings(self, frame):
        """고급 설정 표시/숨김 토글"""
        if self.advanced_expanded.get():
            frame.grid()
        else:
            frame.grid_remove()
    
    def _show_credentials_guide(self, credentials_file):
        """인증 파일 가이드 창 표시"""
        guide_window = tk.Toplevel(self.window)
        guide_window.title("구글 캘린더 인증 파일 설정 가이드")
        guide_window.configure(bg=COLORS['bg_dark'])
        guide_window.geometry("700x600")
        guide_window.transient(self.window)
        guide_window.grab_set()
        
        # 화면 중앙에 배치
        guide_window.update_idletasks()
        x = (guide_window.winfo_screenwidth() // 2) - (700 // 2)
        y = (guide_window.winfo_screenheight() // 2) - (600 // 2)
        guide_window.geometry(f"700x600+{x}+{y}")
        
        # 헤더
        header = tk.Frame(guide_window, bg=COLORS['bg_dark'])
        header.pack(fill=tk.X, padx=20, pady=(20, 10))
        
        title = tk.Label(
            header,
            text="▶ 구글 캘린더 인증 파일 설정",
            bg=COLORS['bg_dark'],
            fg=COLORS['neon_gold'],
            font=('Consolas', 14, 'bold'),
            anchor='w'
        )
        title.pack(side=tk.LEFT)
        
        # 메인 컨테이너
        main_frame = tk.Frame(guide_window, bg=COLORS['bg_dark'])
        main_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=10)
        
        # 스크롤 가능한 프레임
        canvas = tk.Canvas(main_frame, bg=COLORS['bg_dark'], highlightthickness=0)
        scrollbar = tk.Scrollbar(main_frame, orient="vertical", command=canvas.yview)
        scrollable_frame = tk.Frame(canvas, bg=COLORS['bg_dark'])
        
        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )
        
        canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        
        # 안내 내용
        content_frame = tk.Frame(scrollable_frame, bg=COLORS['bg_panel'], relief=tk.FLAT, borderwidth=2)
        content_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        inner = tk.Frame(content_frame, bg=COLORS['bg_panel'])
        inner.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
        
        # 경고 메시지
        warning_frame = tk.Frame(inner, bg=COLORS['bg_accent'], relief=tk.FLAT, borderwidth=1)
        warning_frame.pack(fill=tk.X, pady=(0, 20))
        
        warning_text = f"⚠ 인증 파일을 찾을 수 없습니다:\n{credentials_file}"
        warning_label = tk.Label(
            warning_frame,
            text=warning_text,
            bg=COLORS['bg_accent'],
            fg=COLORS['warning'],
            font=('Consolas', 10, 'bold'),
            anchor='w',
            justify=tk.LEFT,
            padx=15,
            pady=10
        )
        warning_label.pack(anchor='w')
        
        # 단계별 가이드
        steps = [
            {
                "title": "1단계: Google Cloud Console 접속",
                "content": "Google Cloud Console에 접속하여 프로젝트를 생성하거나 기존 프로젝트를 선택합니다."
            },
            {
                "title": "2단계: API 및 서비스 활성화",
                "content": "• 좌측 메뉴에서 'API 및 서비스' > '라이브러리' 선택\n• 'Google Calendar API' 검색 후 활성화"
            },
            {
                "title": "3단계: OAuth 2.0 클라이언트 ID 생성",
                "content": "• 'API 및 서비스' > '사용자 인증 정보' 선택\n• '+ 사용자 인증 정보 만들기' > 'OAuth 클라이언트 ID' 선택\n• 애플리케이션 유형: '데스크톱 앱' 선택\n• 이름 입력 후 '만들기' 클릭"
            },
            {
                "title": "4단계: 인증 파일 다운로드",
                "content": "• 생성된 클라이언트 ID 옆의 다운로드 아이콘(⬇) 클릭\n• JSON 파일이 다운로드됩니다"
            },
            {
                "title": "5단계: 파일 저장",
                "content": f"• 다운로드한 JSON 파일을 다음 경로에 저장:\n  {credentials_file}\n• 파일명을 'credentials.json'으로 변경 (필요시)"
            }
        ]
        
        for i, step in enumerate(steps):
            step_frame = tk.Frame(inner, bg=COLORS['bg_panel'])
            step_frame.pack(fill=tk.X, pady=(0, 15))
            
            step_title = tk.Label(
                step_frame,
                text=step["title"],
                bg=COLORS['bg_panel'],
                fg=COLORS['neon_blue'],
                font=('Consolas', 11, 'bold'),
                anchor='w'
            )
            step_title.pack(anchor='w', pady=(0, 5))
            
            step_content = tk.Label(
                step_frame,
                text=step["content"],
                bg=COLORS['bg_panel'],
                fg=COLORS['text_primary'],
                font=('Consolas', 9),
                anchor='w',
                justify=tk.LEFT
            )
            step_content.pack(anchor='w')
        
        # 링크 버튼
        link_frame = tk.Frame(inner, bg=COLORS['bg_panel'])
        link_frame.pack(fill=tk.X, pady=(10, 0))
        
        def open_cloud_console():
            import webbrowser
            webbrowser.open("https://console.cloud.google.com/")
        
        def open_api_library():
            import webbrowser
            webbrowser.open("https://console.cloud.google.com/apis/library/calendar-json.googleapis.com")
        
        def open_guide():
            import webbrowser
            webbrowser.open("https://developers.google.com/calendar/api/quickstart/python")
        
        console_btn = tk.Button(
            link_frame,
            text="🌐 Google Cloud Console 열기",
            command=open_cloud_console,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 9, 'bold'),
            relief=tk.FLAT,
            padx=15,
            pady=8,
            cursor='hand2'
        )
        console_btn.pack(side=tk.LEFT, padx=(0, 10))
        
        api_btn = tk.Button(
            link_frame,
            text="📚 Calendar API 활성화",
            command=open_api_library,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_blue'],
            font=('Consolas', 9, 'bold'),
            relief=tk.FLAT,
            padx=15,
            pady=8,
            cursor='hand2'
        )
        api_btn.pack(side=tk.LEFT, padx=(0, 10))
        
        guide_btn = tk.Button(
            link_frame,
            text="📖 상세 가이드 보기",
            command=open_guide,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_gold'],
            activebackground=COLORS['bg_panel'],
            activeforeground=COLORS['neon_gold'],
            font=('Consolas', 9, 'bold'),
            relief=tk.FLAT,
            padx=15,
            pady=8,
            cursor='hand2'
        )
        guide_btn.pack(side=tk.LEFT)
        
        # 하단 버튼
        button_frame = tk.Frame(guide_window, bg=COLORS['bg_dark'])
        button_frame.pack(fill=tk.X, padx=20, pady=(10, 20))
        
        def on_close():
            guide_window.destroy()
        
        close_btn = tk.Button(
            button_frame,
            text="닫기",
            command=on_close,
            bg=COLORS['bg_panel'],
            fg=COLORS['text_primary'],
            activebackground=COLORS['bg_accent'],
            activeforeground=COLORS['text_primary'],
            font=('Consolas', 10, 'bold'),
            relief=tk.FLAT,
            padx=30,
            pady=10,
            cursor='hand2'
        )
        close_btn.pack(side=tk.RIGHT)
    
    def _toggle_api_key_visibility(self, entry: tk.Entry):
        """API 키 표시/숨김 토글"""
        if entry.cget("show") == "*":
            entry.config(show="")
        else:
            entry.config(show="*")
    
    def _on_save(self):
        """설정 저장"""
        try:
            # TTS 설정
            tts_type = self.tts_type_var.get()
            tts_config = {
                "type": tts_type,
                "enabled": self.tts_output_enabled_var.get(),
                # 음성 에이전트(캐릭터 일본어 발화)는 GPT-SoVITS 일 때만 적용 (app 측에서도 type 으로 게이트).
                "voice_agent": (
                    self.tts_voice_agent_var.get()
                    if hasattr(self, 'tts_voice_agent_var') and tts_type == "gpt-sovits"
                    else False
                ),
                # TTS 시스템 프롬프트(음성 에이전트가 쓰는 캐릭터/지시 프롬프트)
                "system_prompt": (
                    self.tts_prompt_text.get("1.0", tk.END).strip()
                    if hasattr(self, 'tts_prompt_text') else ""
                )
            }

            if tts_type == "gpt-sovits":
                model_name = self.tts_model_var.get()
                if model_name and model_name in self._tts_model_paths:
                    tts_config["model_path"] = self._tts_model_paths[model_name]
                else:
                    tts_config["model_path"] = ""
                # API URL은 기본값 유지 (직접 라이브러리 사용하므로 필요 없음)
                tts_config["api_url"] = self.current_config.get("tts", {}).get("api_url", "http://localhost:9880")
            
            # 설정 수집
            llm_config = self.current_config.get("llm", {})
            new_config = {
                "llm": {
                    "provider": self.provider_var.get(),
                    "api_key": self.api_key_var.get(),
                    "model": self.model_var.get(),
                    "system_prompt": self.prompt_var.get() if hasattr(self, 'prompt_var') else "default",
                    "bdi_enabled": llm_config.get("bdi_enabled", True)  # BDI 설정 유지
                },
                "voice": {
                    "enabled": self.voice_enabled_var.get(),
                    "language": self.language_var.get()
                },
                "tts": tts_config,
                "ui": {
                    "window_width": int(self.width_var.get()),
                    "window_height": int(self.height_var.get()),
                    "main_display": int(self.main_display_combo.current()) if hasattr(self, 'main_display_combo') else 0,
                    "visualize_display": int(self.visualize_display_combo.current()) if hasattr(self, 'visualize_display_combo') else 1,
                }
            }
            
            # 캘린더 설정
            try:
                update_interval = int(self.update_interval_var.get())
            except ValueError:
                update_interval = 5
            
            new_config["calendar"] = {
                "enabled": self.calendar_enabled_var.get() if hasattr(self, 'calendar_enabled_var') else False,
                "credentials_file": self.credentials_file_var.get() if hasattr(self, 'credentials_file_var') else "credentials.json",
                "token_file": self.token_file_var.get() if hasattr(self, 'token_file_var') else "token.json",
                "update_interval_minutes": update_interval,
                "default_range_days": self.current_config.get("calendar", {}).get("default_range_days", 7)
            }
            
            # 네이버 API 설정
            if hasattr(self, 'naver_enabled_var'):
                new_config["naver"] = {
                    "client_id": self.naver_client_id_var.get() if hasattr(self, 'naver_client_id_var') else "",
                    "client_secret": self.naver_client_secret_var.get() if hasattr(self, 'naver_client_secret_var') else "",
                    "enabled": self.naver_enabled_var.get(),
                    "timeout_sec": 10,
                    "retry": 3,
                    "cache_ttl_sec": 300,
                    "route_time_bucket_minutes": 5
                }
            
            # 네이버 검색 API 설정
            if hasattr(self, 'search_enabled_var'):
                new_config["naver_search"] = {
                    "client_id": self.search_client_id_var.get() if hasattr(self, 'search_client_id_var') else "",
                    "client_secret": self.search_client_secret_var.get() if hasattr(self, 'search_client_secret_var') else "",
                    "enabled": self.search_enabled_var.get()
                }
            
            # 위치 설정
            if hasattr(self, 'location_enabled_var'):
                new_config["location"] = {
                    "enabled": self.location_enabled_var.get() if hasattr(self, 'location_enabled_var') else True,
                    "default_location": self.default_location_var.get() if hasattr(self, 'default_location_var') else "",
                    "use_gps": self.use_gps_var.get() if hasattr(self, 'use_gps_var') else True,
                    "home_location": self.home_location_var.get() if hasattr(self, 'home_location_var') else "",
                    "home_lat": self.home_lat_var.get() if hasattr(self, 'home_lat_var') else 0.0,
                    "home_lng": self.home_lng_var.get() if hasattr(self, 'home_lng_var') else 0.0,
                    "work_location": self.work_location_var.get() if hasattr(self, 'work_location_var') else "",
                    "work_lat": self.work_lat_var.get() if hasattr(self, 'work_lat_var') else 0.0,
                    "work_lng": self.work_lng_var.get() if hasattr(self, 'work_lng_var') else 0.0,
                    "default_lat": self.default_lat_var.get() if hasattr(self, 'default_lat_var') else 0.0,
                    "default_lng": self.default_lng_var.get() if hasattr(self, 'default_lng_var') else 0.0,
                }
            
            # UI에서 수정하지 않는 기존 설정 키 전부 보존 (proactive, transport, unity 등)
            for key, value in self.current_config.items():
                if key not in new_config:
                    new_config[key] = value

            # 저장 콜백 호출
            self.on_save(new_config)
            
            # 창 닫기
            self.window.destroy()
        except ValueError as e:
            import tkinter.messagebox as messagebox
            messagebox.showerror("오류", f"설정 값이 올바르지 않습니다: {e}")
        except Exception as e:
            import tkinter.messagebox as messagebox
            messagebox.showerror("오류", f"설정 저장 실패: {e}")
    
    def _on_cancel(self):
        """설정 취소"""
        self.window.destroy()
    
    def _test_tts(self):
        """TTS 테스트 재생"""
        test_text = self.test_text_var.get().strip()
        if not test_text:
            self.test_status_label.config(text="테스트할 텍스트를 입력하세요.", fg=COLORS['warning'])
            return
        
        # 현재 설정된 TTS 타입과 모델 가져오기
        tts_type = self.tts_type_var.get()
        model_path = None
        
        if tts_type == "gpt-sovits":
            model_name = self.tts_model_var.get()
            if model_name and model_name in self._tts_model_paths:
                model_path = self._tts_model_paths[model_name]
            else:
                self.test_status_label.config(text="TTS 모델을 선택하세요.", fg=COLORS['warning'])
                return
        
        # 테스트용 VoiceSynthesis 생성
        try:
            from .voice import VoiceSynthesis
            import threading
            
            self.test_status_label.config(text="TTS 초기화 중...", fg=COLORS['neon_blue'])
            self.window.update()
            
            # 별도 스레드에서 초기화 및 재생
            def test_thread():
                try:
                    test_tts = VoiceSynthesis(
                        tts_type=tts_type,
                        model_path=model_path,
                        api_url=None
                    )
                    
                    if not test_tts.initialize():
                        self.window.after(0, lambda: self.test_status_label.config(
                            text="TTS 초기화 실패", fg=COLORS['error']
                        ))
                        return
                    
                    self.window.after(0, lambda: self.test_status_label.config(
                        text="재생 중...", fg=COLORS['success']
                    ))
                    
                    # 재생
                    test_tts.speak(test_text, async_mode=False)
                    
                    self.window.after(0, lambda: self.test_status_label.config(
                        text="재생 완료", fg=COLORS['success']
                    ))
                    
                    # 2초 후 상태 메시지 초기화
                    self.window.after(2000, lambda: self.test_status_label.config(
                        text="", fg=COLORS['text_secondary']
                    ))
                    
                except Exception as e:
                    import logging
                    logger = logging.getLogger(__name__)
                    logger.error(f"TTS 테스트 오류: {e}")
                    self.window.after(0, lambda: self.test_status_label.config(
                        text=f"오류: {str(e)[:50]}", fg=COLORS['error']
                    ))
            
            thread = threading.Thread(target=test_thread, daemon=True)
            thread.start()
            
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"TTS 테스트 초기화 오류: {e}")
            self.test_status_label.config(text=f"오류: {str(e)[:50]}", fg=COLORS['error'])

