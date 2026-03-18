"""
디버그 인터페이스 애플리케이션
버그 발생 시 또는 추가 설정 시 사용
"""
import logging
from typing import Dict, List, Optional, Any
from .interfaces import MCUInterface, MCUStatus, GUIInterface, MCUManager
from .config import ConfigManager, LoggingManager


class Application:
    """메인 애플리케이션 클래스 (디버그 인터페이스)"""
    
    def __init__(self, config_path: str = "config.json"):
        self.config = ConfigManager(config_path)
        LoggingManager.setup_logging(self.config)
        self.logger = logging.getLogger(__name__)
        
        self.mcu_manager = MCUManager()
        self.gui: Optional[GUIInterface] = None
        
        self.logger.info("디버그 인터페이스 애플리케이션 초기화 완료")
    
    def set_gui(self, gui: GUIInterface) -> bool:
        """GUI 설정 (이미 초기화된 GUI를 설정)"""
        self.gui = gui
        return self.gui is not None
    
    def start(self) -> None:
        """애플리케이션 시작"""
        self.logger.info("디버그 인터페이스 시작")
        
        # GUI 자동 로드 시도
        if not self.gui:
            try:
                from .gui import TkinterGUI
                gui = TkinterGUI(self.config._config)
                if gui.initialize(parent_window=None):  # 독립 창으로 실행
                    self.gui = gui  # set_gui 대신 직접 설정 (이미 초기화됨)
                    self.logger.info("GUI 로드 성공")
            except ImportError as e:
                self.logger.warning(f"GUI 로드 실패 (tkinter 없음): {e}")
            except Exception as e:
                self.logger.warning(f"GUI 초기화 실패: {e}")
        
        if self.gui:
            # GUI 모드
            self._setup_gui_callbacks()
            # MCU 목록 업데이트
            if hasattr(self.gui, 'update_mcu_list'):
                self.gui.update_mcu_list(self.mcu_manager.list_mcus())
            self.gui.run()
        else:
            # 콘솔 모드
            self._run_console_mode()
    
    def _setup_gui_callbacks(self) -> None:
        """GUI 콜백 설정"""
        if not self.gui:
            return
        
        # MCU 연결 콜백
        self.gui.register_callback("connect_mcu", self._on_connect_mcu)
        self.gui.register_callback("disconnect_mcu", self._on_disconnect_mcu)
        self.gui.register_callback("send_command", self._on_send_command)
        self.gui.register_callback("refresh_status", self._on_refresh_status)
        self.gui.register_callback("scan_bluetooth", self._on_scan_bluetooth)
        
        # MCU 데이터 콜백 설정 (MCU가 등록될 때마다 자동으로 설정됨)
        self._update_mcu_callbacks()
    
    def _update_mcu_callbacks(self) -> None:
        """MCU 콜백 업데이트"""
        for mcu_id in self.mcu_manager.list_mcus():
            mcu = self.mcu_manager.get_mcu(mcu_id)
            if mcu:
                mcu.set_data_callback(lambda data, mid=mcu_id: self._on_receive_data(mid, data))
        
        # GUI의 MCU 목록 업데이트
        if self.gui and hasattr(self.gui, 'update_mcu_list'):
            self.gui.update_mcu_list(self.mcu_manager.list_mcus())
    
    def _on_connect_mcu(self, mcu_id: str) -> bool:
        """MCU 연결 콜백"""
        mcu = self.mcu_manager.get_mcu(mcu_id)
        if mcu:
            result = mcu.connect()
            if result and self.gui:
                self.gui.update_mcu_status(mcu_id, mcu.get_status())
            return result
        return False
    
    def _on_disconnect_mcu(self, mcu_id: str) -> bool:
        """MCU 연결 해제 콜백"""
        mcu = self.mcu_manager.get_mcu(mcu_id)
        if mcu:
            result = mcu.disconnect()
            if result and self.gui:
                self.gui.update_mcu_status(mcu_id, mcu.get_status())
            return result
        return False
    
    def _on_send_command(self, mcu_id: str, command: str, *args, **kwargs) -> Optional[Any]:
        """명령 전송 콜백"""
        result = self.mcu_manager.send_to_mcu(mcu_id, command, *args, **kwargs)
        if self.gui:
            self.gui.display_sent_command(mcu_id, command)
        return result
    
    def _on_refresh_status(self) -> Dict[str, MCUStatus]:
        """상태 새로고침 콜백"""
        statuses = self.mcu_manager.get_all_status()
        if self.gui:
            for mcu_id, status in statuses.items():
                self.gui.update_mcu_status(mcu_id, status)
        return statuses
    
    def _on_scan_bluetooth(self) -> List[Dict[str, Any]]:
        """블루투스 장치 검색 콜백"""
        devices = []
        for mcu_id in self.mcu_manager.list_mcus():
            mcu = self.mcu_manager.get_mcu(mcu_id)
            if mcu:
                bt_interface = mcu.get_bluetooth_interface()
                if bt_interface:
                    found_devices = bt_interface.scan_devices()
                    devices.extend(found_devices)
        
        if self.gui:
            self.gui.show_bluetooth_devices(devices)
        return devices
    
    def _on_receive_data(self, mcu_id: str, data: str) -> None:
        """블루투스 데이터 수신 콜백"""
        self.logger.debug(f"MCU {mcu_id}에서 데이터 수신: {data}")
        if self.gui:
            self.gui.display_received_data(mcu_id, data)
    
    def _run_console_mode(self) -> None:
        """콘솔 모드 실행"""
        self.logger.info("콘솔 모드로 실행 중...")
        print("=" * 50)
        print("MCU Controller - 디버그 인터페이스 (콘솔 모드)")
        print("=" * 50)
        print("MCU Manager 초기화 완료")
        print(f"등록된 MCU 개수: {self.mcu_manager.count()}")
        print("\n현재 GUI가 구현되지 않아 콘솔 모드로 실행됩니다.")
        print("GUI를 구현하거나 MCU를 등록하여 사용하세요.")
        print("\n프로그램을 종료하려면 Ctrl+C를 누르거나 Enter를 입력하세요.")
        try:
            input()  # 사용자 입력 대기
        except (KeyboardInterrupt, EOFError):
            pass
    
    def shutdown(self) -> None:
        """애플리케이션 종료"""
        self.logger.info("디버그 인터페이스 종료 중...")
        self.mcu_manager.disconnect_all()
        if self.gui:
            self.gui.close()
        self.logger.info("디버그 인터페이스 종료 완료")

