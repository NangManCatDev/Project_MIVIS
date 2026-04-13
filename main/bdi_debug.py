"""
BDI 디버그 창 모듈
BDI 프롬프트 상태를 확인하고 디버깅할 수 있는 GUI
"""
import tkinter as tk
from tkinter import ttk, scrolledtext
from typing import Optional, Dict, Any, Callable
from .prompt_manager import PromptManager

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


class BDIDebugWindow:
    """BDI 디버그 창"""
    
    def __init__(self, parent_window: Optional[tk.Tk], config: Dict[str, Any], llm_client=None):
        """
        Args:
            parent_window: 부모 윈도우 (None이면 독립 창)
            config: 설정 딕셔너리
            llm_client: LLM 클라이언트 (프롬프트 정보 가져오기용)
        """
        self.parent_window = parent_window
        self.config = config
        self.llm_client = llm_client
        self.root: Optional[tk.Toplevel] = None
        self.prompt_manager = PromptManager()
        
        # UI 컴포넌트
        self.status_label: Optional[tk.Label] = None
        self.prompt_name_label: Optional[tk.Label] = None
        self.bdi_status_label: Optional[tk.Label] = None
        self.original_prompt_text: Optional[scrolledtext.ScrolledText] = None
        self.wrapped_prompt_text: Optional[scrolledtext.ScrolledText] = None
        self.bdi_template_text: Optional[scrolledtext.ScrolledText] = None
    
    def initialize(self) -> bool:
        """GUI 초기화"""
        try:
            # 부모 윈도우가 있으면 Toplevel, 없으면 독립 창
            if self.parent_window:
                self.root = tk.Toplevel(self.parent_window)
                # transient() 금지: 부모가 withdraw()된 상태면 자식도 숨겨짐
            else:
                self.root = tk.Tk()
            
            self.root.title("JARVIS - BDI 디버그 창")
            
            # 윈도우 크기 설정
            width = 1400
            height = 900
            
            # 화면 중앙에 배치
            screen_width = self.root.winfo_screenwidth()
            screen_height = self.root.winfo_screenheight()
            x = (screen_width - width) // 2
            y = (screen_height - height) // 2
            self.root.geometry(f"{width}x{height}+{x}+{y}")
            
            self.root.resizable(True, True)
            self.root.minsize(1000, 700)
            
            # 다크 테마 적용
            self.root.configure(bg=COLORS['bg_dark'])
            
            # ttk 스타일 설정
            self._setup_ttk_styles()
            
            # 종료 이벤트 처리
            self.root.protocol("WM_DELETE_WINDOW", self.close)
            
            return self.create_main_window()
        except Exception as e:
            print(f"BDI 디버그 창 초기화 실패: {e}")
            return False
    
    def _setup_ttk_styles(self):
        """ttk 스타일 설정"""
        style = ttk.Style()
        style.theme_use('clam')
        
        # 버튼 스타일
        style.configure('Jarvis.TButton',
                       background=COLORS['bg_accent'],
                       foreground=COLORS['neon_blue'],
                       borderwidth=0,
                       focuscolor='none')
        style.map('Jarvis.TButton',
                 background=[('active', COLORS['bg_panel'])])
    
    def create_main_window(self) -> bool:
        """메인 윈도우 생성"""
        try:
            # 메인 컨테이너
            main_container = tk.Frame(self.root, bg=COLORS['bg_dark'])
            main_container.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
            
            # 헤더
            header = tk.Frame(main_container, bg=COLORS['bg_dark'])
            header.pack(fill=tk.X, pady=(0, 20))
            
            title = self._create_label(
                header,
                "BDI 디버그 창",
                font_size=20,
                color=COLORS['neon_gold'],
                bold=True
            )
            title.pack(side=tk.LEFT)
            
            # 상태 정보 프레임
            status_frame = tk.Frame(header, bg=COLORS['bg_dark'])
            status_frame.pack(side=tk.RIGHT)
            
            self.status_label = self._create_label(
                status_frame,
                "● 활성",
                font_size=12,
                color=COLORS['success']
            )
            self.status_label.pack(side=tk.RIGHT, padx=(10, 0))
            
            # 정보 패널 (상단)
            info_frame = tk.Frame(main_container, bg=COLORS['bg_panel'], relief=tk.FLAT)
            info_frame.pack(fill=tk.X, pady=(0, 20))
            
            info_inner = tk.Frame(info_frame, bg=COLORS['bg_panel'])
            info_inner.pack(fill=tk.X, padx=15, pady=15)
            
            # 프롬프트 정보
            llm_config = self.config.get("llm", {})
            prompt_name = llm_config.get("system_prompt", "default")
            bdi_enabled = llm_config.get("bdi_enabled", True)
            
            info_text = f"프롬프트: {prompt_name} | BDI 모드: {'활성화' if bdi_enabled else '비활성화'}"
            if self.llm_client and hasattr(self.llm_client, 'system_prompt'):
                prompt_length = len(self.llm_client.system_prompt)
                info_text += f" | 프롬프트 길이: {prompt_length}자"
                bdi_applied = "[BDI Model" in self.llm_client.system_prompt
                info_text += f" | BDI 적용: {'예' if bdi_applied else '아니오'}"
            
            info_label = self._create_label(
                info_inner,
                info_text,
                font_size=11,
                color=COLORS['text_primary']
            )
            info_label.pack(anchor='w')
            
            # 메인 컨텐츠 (3개 패널)
            content_frame = tk.Frame(main_container, bg=COLORS['bg_dark'])
            content_frame.pack(fill=tk.BOTH, expand=True)
            
            # 왼쪽: 원본 프롬프트
            left_panel = self._create_panel(
                content_frame,
                "원본 프롬프트",
                side=tk.LEFT
            )
            
            # 가운데: BDI 래핑된 프롬프트
            middle_panel = self._create_panel(
                content_frame,
                "BDI 래핑된 프롬프트",
                side=tk.LEFT
            )
            
            # 오른쪽: BDI 템플릿
            right_panel = self._create_panel(
                content_frame,
                "BDI 템플릿",
                side=tk.LEFT
            )
            
            # 데이터 로드 및 표시
            self._load_and_display_data(prompt_name, bdi_enabled)
            
            # 새로고침 버튼
            button_frame = tk.Frame(main_container, bg=COLORS['bg_dark'])
            button_frame.pack(fill=tk.X, pady=(20, 0))
            
            refresh_btn = self._create_button(
                button_frame,
                "🔄 새로고침",
                self._on_refresh,
                COLORS['neon_blue']
            )
            refresh_btn.pack(side=tk.LEFT, padx=(0, 10))
            
            close_btn = self._create_button(
                button_frame,
                "✕ 닫기",
                self.close,
                COLORS['neon_red']
            )
            close_btn.pack(side=tk.LEFT)
            
            return True
        except Exception as e:
            print(f"메인 윈도우 생성 실패: {e}")
            return False
    
    def _create_panel(self, parent, title: str, side: str = tk.LEFT) -> tk.Frame:
        """패널 생성"""
        panel = tk.Frame(parent, bg=COLORS['bg_panel'], relief=tk.FLAT)
        panel.pack(side=side, fill=tk.BOTH, expand=True, padx=(0, 10))
        
        # 제목
        title_label = self._create_label(
            panel,
            title,
            font_size=14,
            color=COLORS['neon_blue'],
            bold=True
        )
        title_label.pack(anchor='w', padx=15, pady=(15, 10))
        
        # 텍스트 영역
        text_frame = tk.Frame(panel, bg=COLORS['bg_panel'])
        text_frame.pack(fill=tk.BOTH, expand=True, padx=15, pady=(0, 15))
        
        text_widget = scrolledtext.ScrolledText(
            text_frame,
            bg=COLORS['bg_accent'],
            fg=COLORS['neon_blue'],
            insertbackground=COLORS['neon_blue'],
            font=('Consolas', 10),
            relief=tk.FLAT,
            borderwidth=0,
            wrap=tk.WORD,
            state=tk.NORMAL
        )
        text_widget.pack(fill=tk.BOTH, expand=True)
        
        # 패널별로 텍스트 위젯 저장
        if "원본" in title:
            self.original_prompt_text = text_widget
        elif "BDI 래핑" in title:
            self.wrapped_prompt_text = text_widget
        elif "템플릿" in title:
            self.bdi_template_text = text_widget
        
        return panel
    
    def _load_and_display_data(self, prompt_name: str, bdi_enabled: bool):
        """데이터 로드 및 표시"""
        try:
            # 원본 프롬프트 로드
            original_prompt = self.prompt_manager.load_prompt(prompt_name)
            if not original_prompt:
                original_prompt = self.prompt_manager.get_default_prompt()
            
            if self.original_prompt_text:
                self.original_prompt_text.delete(1.0, tk.END)
                self.original_prompt_text.insert(1.0, original_prompt)
                self.original_prompt_text.config(state=tk.DISABLED)
            
            # BDI 템플릿 로드
            bdi_template = self.prompt_manager.load_bdi_template()
            if self.bdi_template_text:
                self.bdi_template_text.delete(1.0, tk.END)
                if bdi_template:
                    self.bdi_template_text.insert(1.0, bdi_template)
                else:
                    self.bdi_template_text.insert(1.0, "BDI 템플릿 파일을 찾을 수 없습니다.")
                self.bdi_template_text.config(state=tk.DISABLED)
            
            # BDI 래핑된 프롬프트
            if bdi_enabled:
                wrapped_prompt = self.prompt_manager.wrap_with_bdi(original_prompt)
            else:
                wrapped_prompt = original_prompt
            
            if self.wrapped_prompt_text:
                self.wrapped_prompt_text.delete(1.0, tk.END)
                self.wrapped_prompt_text.insert(1.0, wrapped_prompt)
                self.wrapped_prompt_text.config(state=tk.DISABLED)
            
            # LLM 클라이언트의 실제 프롬프트와 비교
            if self.llm_client and hasattr(self.llm_client, 'system_prompt'):
                actual_prompt = self.llm_client.system_prompt
                if actual_prompt != wrapped_prompt:
                    # 실제 사용 중인 프롬프트가 다르면 경고 표시
                    if self.wrapped_prompt_text:
                        self.wrapped_prompt_text.config(state=tk.NORMAL)
                        self.wrapped_prompt_text.insert(tk.END, "\n\n" + "="*60 + "\n")
                        self.wrapped_prompt_text.insert(tk.END, "⚠ 실제 LLM에 전달된 프롬프트:\n")
                        self.wrapped_prompt_text.insert(tk.END, "="*60 + "\n")
                        self.wrapped_prompt_text.insert(tk.END, actual_prompt)
                        self.wrapped_prompt_text.config(state=tk.DISABLED)
        except Exception as e:
            print(f"데이터 로드 실패: {e}")
    
    def _on_refresh(self):
        """새로고침"""
        llm_config = self.config.get("llm", {})
        prompt_name = llm_config.get("system_prompt", "default")
        bdi_enabled = llm_config.get("bdi_enabled", True)
        self._load_and_display_data(prompt_name, bdi_enabled)
    
    def _create_label(self, parent, text: str, font_size: int = 12,
                     color: str = None, bold: bool = False) -> tk.Label:
        """라벨 생성"""
        if color is None:
            color = COLORS['neon_blue']
        
        font_family = ('Consolas', 'Courier New', 'monospace')
        font_weight = 'bold' if bold else 'normal'
        font = (font_family[0], font_size, font_weight)
        
        return tk.Label(
            parent,
            text=text,
            font=font,
            bg=COLORS['bg_dark'] if parent.cget('bg') == COLORS['bg_dark'] else parent.cget('bg'),
            fg=color,
            anchor='w'
        )
    
    def _create_button(self, parent, text: str, command: Callable,
                      color: str = None) -> tk.Button:
        """버튼 생성"""
        if color is None:
            color = COLORS['neon_blue']
        
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=COLORS['bg_accent'],
            fg=color,
            font=('Consolas', 10, 'bold'),
            relief=tk.FLAT,
            borderwidth=2,
            padx=15,
            pady=8,
            cursor='hand2',
            activebackground=COLORS['bg_panel'],
            activeforeground=color
        )
    
    def close(self):
        """창 닫기"""
        if self.root:
            try:
                if isinstance(self.root, tk.Toplevel):
                    self.root.destroy()
                else:
                    self.root.quit()
            except:
                pass
    
    def run(self):
        """GUI 실행"""
        if self.root:
            self.root.mainloop()

