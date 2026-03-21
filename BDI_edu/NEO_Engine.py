
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import re
import sys
import ctypes
from datetime import datetime

class NeoConsole:
    def __init__(self):
        # 라이브러리 로드 (리눅스 기준)
        lib_path = os.path.abspath("./libNeoDLL.so")
        if not os.path.exists(lib_path):
            print(f"[오류] {lib_path} 파일이 없습니다.")
            sys.exit(1)

        self.lib = ctypes.cdll.LoadLibrary(lib_path)
        
        # NEO_EventEngine 함수 설정
        self.neoEventEngine = self.lib.NEO_EventEngine
        self.neoEventEngine.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        self.neoEventEngine.restype = ctypes.c_int
        
        # NEO_Init 함수 설정 (매개변수 없음)
        self.neoInit = self.lib.NEO_Init
        self.neoInit.argtypes = []
        self.neoInit.restype = ctypes.c_int
        
        # Init_NEO 함수 설정 (매개변수 없음)
        self.initNeo = self.lib._Z8Init_NEOv
        self.initNeo.argtypes = []
        self.initNeo.restype = ctypes.c_int

        print("✅ NEO DLL 로드 완료:", lib_path)
        self._init_neo()

    def _init_neo(self):
        """NEO 엔진 초기화"""
        try:
            # 먼저 Init_NEO 호출 (C++ 스타일 초기화)
            print("🔄 Init_NEO 호출 중...")
            init_result = self.initNeo()
            if init_result == 0:
                print("✅ Init_NEO 완료")
            else:
                print(f"⚠️ Init_NEO 경고 (코드: {init_result}) - 계속 진행")
            
            # 그 다음 NEO_Init 호출
            print("🔄 NEO_Init 호출 중...")
            init_result2 = self.neoInit()
            if init_result2 == 0:
                print("✅ NEO_Init 완료")
            else:
                print(f"⚠️ NEO_Init 경고 (코드: {init_result2}) - 계속 진행")
            
            # 마지막으로 EventEngine으로 초기화 명령 실행
            print("🔄 EventEngine 초기화 중...")
            buf = ctypes.create_string_buffer(1024)
            cmd_buf = ctypes.create_string_buffer(b"(init)")
            result = self.neoEventEngine(cmd_buf, buf)
            
            if result == 0:
                print("✅ NEO 엔진 초기화 완료")
                response = buf.value.decode(errors="ignore")
                if response.strip():
                    print(f"📝 응답: {response}")
            else:
                print(f"⚠️ NEO 엔진 초기화 경고 (코드: {result})")
                response = buf.value.decode(errors="ignore")
                if response.strip():
                    print(f"📝 응답: {response}")
                    
        except Exception as e:
            print(f"❌ NEO 엔진 초기화 실패: {e}")
            # 초기화 실패해도 계속 진행 (일부 기능은 작동할 수 있음)
            print("⚠️ 경고: 초기화에 실패했지만 계속 진행합니다.")

    def execute(self, code: str):
        """NEO 명령 실행"""
        if not code or not code.strip():
            print("❌ 빈 명령입니다.")
            return
            
        try:
            buf = ctypes.create_string_buffer(4096)
            cmd = code.strip().encode("utf-8")
            cmd_buf = ctypes.create_string_buffer(cmd)
            # create_string_buffer는 이미 포인터이므로 직접 전달
            result_code = self.neoEventEngine(cmd_buf, buf)
            result = buf.value.decode(errors="ignore")
            
            if result_code == 0:
                print(result)
            else:
                print(f"⚠️ 명령 실행 경고 (코드: {result_code})")
                print(result)
                
        except Exception as e:
            print(f"❌ [실행 오류] {e}")
            import traceback
            traceback.print_exc()

    def run_console(self):
        """터미널 상호작용 모드"""
        print("=== NEO Console CLI ===")
        print("명령을 입력하세요. (exit 입력 시 종료)")
        while True:
            try:
                code = input("neo> ").strip()
                if not code:
                    continue
                if code.lower() in ("exit", "quit"):
                    print("종료합니다.")
                    break
                self.execute(code)
            except KeyboardInterrupt:
                print("\n종료합니다.")
                break
            except EOFError:
                print("\nEOF - 종료합니다.")
                break

if __name__ == "__main__":
    console = NeoConsole()
    # CLI 실행
    if len(sys.argv) > 1:
        # 파일 실행모드: python3 neoconsole_cli.py script.neo
        file_path = sys.argv[1]
        if os.path.exists(file_path):
            with open(file_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    print(f"→ {line}")
                    console.execute(line)
        else:
            print(f"[오류] 파일을 찾을 수 없습니다: {file_path}")
    else:
        # 인터랙티브 모드
        console.run_console()
