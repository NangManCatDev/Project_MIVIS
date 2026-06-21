"""
tts_trainer.py — 탭 안에서 GPT-SoVITS(v2Pro) 음성 모델을 학습시키는 오케스트레이터.

GPT-SoVITS/webui.py 가 하던 일(환경변수 세팅 → 전처리/학습 스크립트를 subprocess 로
실행 → tmp config 작성 → 가중치 export)을 단일 GPU·단일 작업 기준으로 감싼다.
- torch/GSV 를 이 프로세스에서 import 하지 않는다(상주 TTS 의 VRAM 과 분리). env 만 세팅하고
  자식 python 을 띄운다. 자식이 알아서 torch 를 잡는다.
- wav 폴더 + .list 전사파일은 "사용자가 준비"한다는 전제(데이터셋 빌딩은 범위 밖).

흐름(한 작업 = 순차):
  (선택)전처리 4단계  →  s1 학습  →  s2 학습
  전처리: 1-get-text → 2-get-hubert-wav32k → 2-get-sv(Pro 전용) → 3-get-semantic
  (single-GPU 라 i_part=0/all_parts=1, 끝나면 part 파일 병합)

이벤트(on_event(kind, payload)):
  "stage"(str)        단계 전환 — "preprocess"/"train_s1"/"train_s2"/"done"/"stopped"/"error"
  "log"(str)          자식 stdout 한 줄
  "progress"(dict)    {stage, epoch?, total?, loss?, pct?}
  "done"(dict)        {ok, stage, files:{gpt:[],sovits:[]}}
  "error"(dict)       {error}

webui.py 참조 함수: open1a/open1b/open1c(전처리), open1Ba(s2), open1Bb(s1), kill_process.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional

import logging

logger = logging.getLogger(__name__)

# ─── 경로 상수 (GPT-SoVITS/config.py 의 값을 미러) ─────────────────────────────
# main/tts_trainer.py → 부모(repo 루트) → GPT-SoVITS/
REPO_ROOT = Path(__file__).resolve().parent.parent
GSV_DIR = REPO_ROOT / "GPT-SoVITS"          # 모든 자식의 cwd (스크립트가 상대경로 가정)
TEMP_DIR = GSV_DIR / "TEMP"                  # tmp config 출력
PY_EXEC = sys.executable or "python"

VERSION = "v2Pro"
EXP_ROOT = "logs"                            # GSV_DIR 기준 상대 — opt_dir = logs/<exp_name>

# 사전학습 모델(GSV_DIR 기준 상대). config.py 의 v2Pro 값과 일치.
BERT_DIR = "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large"
CNHUBERT_DIR = "GPT_SoVITS/pretrained_models/chinese-hubert-base"
SV_PATH = "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt"
PRETRAIN_S2G = "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2Pro.pth"
PRETRAIN_S2D = "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2Pro.pth"
PRETRAIN_S1 = "GPT_SoVITS/pretrained_models/s1v3.ckpt"

S1_BASE_CFG = "GPT_SoVITS/configs/s1longer-v2.yaml"
S2_BASE_CFG = "GPT_SoVITS/configs/s2v2Pro.json"

# export(추론용) 가중치 폴더 — voice.scan_model_files 가 스캔하는 접두사와 반드시 일치.
GPT_WEIGHT_DIR = "GPT_weights_v2Pro"
SOVITS_WEIGHT_DIR = "SoVITS_weights_v2Pro"

# 전처리 산출물(opt_dir 하위) — 검증/스킵 가드용
OUT_TEXT = "2-name2text.txt"
OUT_SEMANTIC = "6-name2semantic.tsv"

# 8GB 1-GPU 권장 기본값. config.json["tts_train"] 가 있으면 거기서 덮어쓴다.
DEFAULTS: Dict[str, object] = {
    "version": VERSION,
    "s1_epochs": 15, "s1_batch": 8, "s1_save_every": 5,
    "s2_epochs": 8, "s2_batch": 4, "s2_save_every": 4,
    "text_low_lr_rate": 0.4, "if_dpo": False,
    "gpu": 0, "is_half": True,
    "if_save_latest": True, "if_save_every_weights": True,
    "grad_ckpt": False, "lora_rank": 32,
    "free_vram_during_train": True,
}


def required_pretrained() -> List[str]:
    """학습에 필요한 사전학습 파일 절대경로 목록(존재 체크용)."""
    return [str((GSV_DIR / p)) for p in
            (BERT_DIR, CNHUBERT_DIR, SV_PATH, PRETRAIN_S2G, PRETRAIN_S2D, PRETRAIN_S1)]


def _cuda_available() -> bool:
    """torch.cuda.is_available() — +cpu 빌드면 CUDA 박스에서도 False(학습 게이트용).
    이 프로세스에서 torch 를 import 하지만 추론 모델을 띄우진 않으므로 VRAM 영향 미미."""
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False


# loss/epoch/진행 파싱(자식 stdout). GPT-SoVITS 실제 출력 포맷에 맞춰 관대하게.
#  - tqdm 막대: " 46%|████▌    | 22/48 [..." → step 진행률(가장 매끄러움)
#  - Lightning rich progress 는 컬럼을 세로로 쪼개 출력해 "키:" 와 "숫자" 가 다른 줄에
#    나올 수 있다 → loss 키를 본 뒤 다음 숫자-only 줄을 값으로 페어링(_pending_loss).
#  - loss: 같은 줄 "total_loss_epoch: 800.8" / "loss=1.2" 둘 다.
#  - epoch: "Epoch 0/0", "====> Epoch: 1", "Train Epoch: 1".
_RE_TQDM = re.compile(r'(\d+)%\|.*?\|\s*(\d+)\s*/\s*(\d+)')
# inline loss: "total_loss_epoch: 800.8", "loss=1.2", "loss_gen=2.3"(s2) 등 loss* 키 뒤 실수.
_RE_LOSS_INLINE = re.compile(r'\b(?:total_loss\w*|loss\w*)["\']?\s*[=:]\s*([0-9]+\.[0-9]+)', re.I)
# 키만 있는 줄(rich progress 세로 분리): "total_loss_epoch:" 로 끝남.
_RE_LOSS_KEY = re.compile(r'\b(?:total_loss\w*|loss\w*)\s*[:=]?\s*$', re.I)
# 키 줄 다음의 값: 줄 시작 실수(뒤에 다음 키가 붙어도 됨 — "800.849 lr_epoch:").
_RE_NUM_LEAD = re.compile(r'^\s*([0-9]+\.[0-9]+)')
_RE_EPOCH = re.compile(r'\bepoch[ _:]*(\d+)\s*/\s*(\d+)|\bepoch[ _:]+(\d+)', re.I)


class TtsTrainer:
    """단일 작업 GPT-SoVITS 학습 오케스트레이터. 인스턴스 1개를 app 이 소유."""

    # 프로세스 전역 단일 작업 락(동시 두 작업 금지).
    _LOCK = threading.Lock()

    def __init__(self, on_event: Optional[Callable[[str, object], None]] = None,
                 config: Optional[dict] = None):
        self._on_event = on_event or (lambda kind, payload: None)
        self._config = config or {}
        self.proc: Optional[subprocess.Popen] = None
        self.job_id: Optional[str] = None
        self.stage: str = "idle"
        self.cancelled: bool = False
        self.loss_points: List[Dict[str, float]] = []
        self._last_log: str = ""
        self._thread: Optional[threading.Thread] = None
        self._n_total_epoch: int = 0
        self._pending_loss: bool = False   # 멀티라인 loss 페어링 상태(키 줄 다음 숫자 줄)

    # ─── 이벤트 헬퍼 ─────────────────────────────────────────────────────────
    def _emit(self, kind: str, payload: object):
        try:
            self._on_event(kind, payload)
        except Exception as e:
            logger.debug("on_event(%s) 오류: %s", kind, e)

    def _set_stage(self, stage: str):
        self.stage = stage
        self._emit("stage", stage)

    def _log(self, line: str):
        self._last_log = line
        self._emit("log", line)

    # ─── 기본값 ──────────────────────────────────────────────────────────────
    def defaults(self) -> dict:
        d = dict(DEFAULTS)
        d.update(self._config.get("tts_train", {}) or {})
        return d

    # ─── 검증(읽기 전용, 자식 안 띄움) ────────────────────────────────────────
    def validate_dataset(self, char: str, wav_dir: str, list_path: str) -> dict:
        errors: List[str] = []
        warnings: List[str] = []
        n_items = 0
        cuda_ok = _cuda_available()

        char = (char or "").strip()
        if not char:
            errors.append("캐릭터(실험) 이름을 입력하세요.")
        elif re.search(r'[\\/:*?"<>|]', char):
            errors.append("캐릭터 이름에 \\ / : * ? \" < > | 는 쓸 수 없습니다.")

        wp = Path(wav_dir) if wav_dir else None
        if not wp or not wp.is_dir():
            errors.append(f"wav 폴더가 없습니다: {wav_dir}")

        lp = Path(list_path) if list_path else None
        if not lp or not lp.is_file():
            errors.append(f".list 파일이 없습니다: {list_path}")
        else:
            # .list 포맷: wav경로|화자|언어|텍스트  (4컬럼). wav 존재 매칭.
            try:
                lines = lp.read_text(encoding="utf-8").strip().splitlines()
            except Exception as e:
                errors.append(f".list 읽기 실패: {e}")
                lines = []
            missing_wav = 0
            for ln in lines:
                ln = ln.strip()
                if not ln:
                    continue
                parts = ln.split("|")
                if len(parts) < 4:
                    warnings.append(f"4컬럼(wav|화자|언어|텍스트) 아님: {ln[:40]}…")
                    continue
                n_items += 1
                wav_name = Path(parts[0]).name
                if wp and wp.is_dir() and not (wp / wav_name).exists():
                    missing_wav += 1
            if n_items == 0:
                errors.append(".list 에 유효한(4컬럼) 항목이 없습니다.")
            if missing_wav:
                warnings.append(f"wav 폴더에 없는 항목 {missing_wav}개 — 경로/파일명 확인.")
            if 0 < n_items < 5:
                warnings.append(f"항목이 {n_items}개로 적습니다(권장 수십개 이상).")

        if not cuda_ok:
            errors.append("CUDA 사용 불가 — GPU(+cu) torch 빌드가 필요합니다. 학습 불가.")

        miss = [p for p in required_pretrained() if not Path(p).exists()]
        if miss:
            errors.append("사전학습 모델 누락: " + ", ".join(Path(m).name for m in miss))

        return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings,
                "cuda_ok": cuda_ok, "n_items": n_items}

    def check_env(self) -> dict:
        miss = [p for p in required_pretrained() if not Path(p).exists()]
        cuda_ok = _cuda_available()
        return {"ok": (not miss) and cuda_ok, "missing": miss, "cuda_ok": cuda_ok}

    # ─── 작업 시작/중지/상태 ─────────────────────────────────────────────────
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, payload: dict) -> dict:
        if not self._LOCK.acquire(blocking=False):
            return {"ok": False, "error": "이미 학습 작업이 진행 중입니다."}
        try:
            char = (payload.get("char") or "").strip()
            wav_dir = payload.get("wav_dir") or ""
            list_path = payload.get("list_path") or ""
            v = self.validate_dataset(char, wav_dir, list_path)
            # 전처리를 건너뛰면 wav/list 누락은 막지 않되 사전모델/CUDA 는 필수.
            if not payload.get("do_preprocess", True):
                v = {"ok": v["cuda_ok"] and not [p for p in required_pretrained()
                                                 if not Path(p).exists()],
                     "errors": [], "cuda_ok": v["cuda_ok"]}
            if not v["ok"]:
                self._LOCK.release()
                return {"ok": False, "error": "; ".join(v.get("errors") or ["검증 실패"])}

            adv = dict(self.defaults())
            adv.update(payload.get("advanced") or {})

            self.cancelled = False
            self.loss_points = []
            self.job_id = self._make_job_id()
            self._payload = {"char": char, "wav_dir": wav_dir, "list_path": list_path,
                             "do_preprocess": payload.get("do_preprocess", True),
                             "train_s1": payload.get("train_s1", True),
                             "train_s2": payload.get("train_s2", True),
                             "adv": adv}
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
            return {"ok": True, "job_id": self.job_id}
        except Exception as e:
            try:
                self._LOCK.release()
            except RuntimeError:
                pass
            logger.exception("start 오류")
            return {"ok": False, "error": str(e)}

    def stop(self) -> dict:
        self.cancelled = True
        self._kill_proc()
        return {"ok": True}

    def status(self) -> dict:
        return {"ok": True, "stage": self.stage, "job_id": self.job_id,
                "running": self.is_running(), "loss_points": self.loss_points,
                "last_log": self._last_log}

    @staticmethod
    def _make_job_id() -> str:
        # Date.now 미사용 환경 호환을 위해 pid+counter 기반(시간 안 씀).
        return f"job_{os.getpid()}_{id(object())}"

    # ─── 러너 ────────────────────────────────────────────────────────────────
    def _run(self):
        p = self._payload
        try:
            char = p["char"]
            opt_dir = f"{EXP_ROOT}/{char}"          # GSV_DIR 기준 상대
            (GSV_DIR / opt_dir).mkdir(parents=True, exist_ok=True)
            TEMP_DIR.mkdir(parents=True, exist_ok=True)

            if p["do_preprocess"]:
                self._set_stage("preprocess")
                self._preprocess(char, p["wav_dir"], p["list_path"], opt_dir, p["adv"])
                if self.cancelled:
                    return self._finish_stopped()

            if p["train_s1"] and not self.cancelled:
                self._set_stage("train_s1")
                self._train_s1(char, opt_dir, p["adv"])
                if self.cancelled:
                    return self._finish_stopped()

            if p["train_s2"] and not self.cancelled:
                self._set_stage("train_s2")
                self._train_s2(char, opt_dir, p["adv"])
                if self.cancelled:
                    return self._finish_stopped()

            self._finish_done(char)
        except _Cancelled:
            self._finish_stopped()
        except Exception as e:
            logger.exception("학습 러너 오류")
            self._set_stage("error")
            self._emit("error", {"error": str(e)})
        finally:
            self.proc = None
            try:
                self._LOCK.release()
            except RuntimeError:
                pass

    def _finish_done(self, char: str):
        self._set_stage("done")
        files = self._scan_exports(char)
        self._emit("done", {"ok": True, "stage": "done", "files": files})

    def _finish_stopped(self):
        self._set_stage("stopped")
        self._emit("done", {"ok": False, "stage": "stopped", "files": {"gpt": [], "sovits": []}})

    def _scan_exports(self, char: str) -> Dict[str, List[str]]:
        """export 폴더에서 이 캐릭터의 gpt/sovits 파일명 목록(접두사 필터)."""
        gpt_dir = GSV_DIR / GPT_WEIGHT_DIR
        sov_dir = GSV_DIR / SOVITS_WEIGHT_DIR
        gpt = sorted(f.name for f in gpt_dir.glob(f"{char}-*.ckpt")) if gpt_dir.exists() else []
        sov = sorted(f.name for f in sov_dir.glob(f"{char}_*.pth")) if sov_dir.exists() else []
        return {"gpt": gpt, "sovits": sov}

    # ─── 자식 실행 공통 ──────────────────────────────────────────────────────
    def _child_env(self, extra: Dict[str, str]) -> Dict[str, str]:
        env = os.environ.copy()
        # GSV 스크립트가 상대 import 하므로 sys.path 대신 PYTHONPATH 주입(webui 의 -s 대체).
        pp = f"{GSV_DIR}{os.pathsep}{GSV_DIR / 'GPT_SoVITS'}"
        if env.get("PYTHONPATH"):
            pp = pp + os.pathsep + env["PYTHONPATH"]
        env["PYTHONPATH"] = pp
        # cp949 윈도우에서 GSV 중국어 stdout 이 깨져 죽으면 로그/loss 파싱 불가 → UTF-8 강제.
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["version"] = VERSION
        env.update(extra)
        return env

    def _spawn(self, script_rel: str, extra_env: Dict[str, str]):
        """자식 1개를 실행하며 stdout 을 끝까지 스트리밍. 끝나면 returncode 반환.
        cancelled 면 중간에 죽임(_Cancelled raise)."""
        if self.cancelled:
            raise _Cancelled()
        cmd = [PY_EXEC, str((GSV_DIR / script_rel))]
        self._log(f"$ {script_rel}")
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP  # taskkill /T 로 트리 정리
        self.proc = subprocess.Popen(
            cmd, cwd=str(GSV_DIR), env=self._child_env(extra_env),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=creationflags,
        )
        for line in self.proc.stdout:
            line = line.rstrip("\n")
            if line:
                self._log(line)
                self._parse_progress(line)
            if self.cancelled:
                self._kill_proc()
                break
        rc = self.proc.wait()
        self.proc = None
        if self.cancelled:
            raise _Cancelled()
        if rc != 0:
            raise RuntimeError(f"{script_rel} 실패(exit {rc}). 로그를 확인하세요.")
        return rc

    def _parse_progress(self, line: str):
        ev: Dict[str, float] = {"stage": self.stage}

        # 1) 진행률 — tqdm 막대 "46%|...| 22/48" 의 step 비율을 1차로 사용(가장 매끄러움).
        mt = _RE_TQDM.search(line)
        if mt:
            cur, tot = int(mt.group(2)), int(mt.group(3))
            if tot > 0:
                ev["pct"] = round(min(1.0, cur / tot) * 100, 1)
        else:
            # 2) tqdm 이 없으면 epoch 비율로 진행률.
            me = _RE_EPOCH.search(line)
            if me:
                if me.group(1) and me.group(2):       # "Epoch 0/0"
                    ep, tot = int(me.group(1)), int(me.group(2))
                    ev["epoch"] = ep
                    if tot > 0:
                        ev["pct"] = round(min(1.0, ep / tot) * 100, 1)
                elif me.group(3):                     # "Epoch: 1"
                    ep = int(me.group(3))
                    ev["epoch"] = ep
                    if self._n_total_epoch:
                        ev["total"] = self._n_total_epoch
                        ev["pct"] = round(min(1.0, ep / self._n_total_epoch) * 100, 1)

        # 3) loss — 같은 줄(inline) 우선, 없으면 멀티라인(키만 있는 줄 → 다음 숫자-only 줄) 페어링.
        loss_val = None
        ml = _RE_LOSS_INLINE.search(line)
        if ml:
            loss_val = float(ml.group(1))
            self._pending_loss = False
        elif self._pending_loss:
            mn = _RE_NUM_LEAD.match(line)
            if mn:
                loss_val = float(mn.group(1))
            self._pending_loss = False     # 다음 줄이 숫자가 아니면 페어링 포기
        elif _RE_LOSS_KEY.search(line):
            self._pending_loss = True      # 키만 본 줄 — 다음 줄 숫자를 값으로

        if loss_val is not None:
            ev["loss"] = loss_val
            self.loss_points.append({"x": len(self.loss_points), "y": loss_val})

        if len(ev) > 1:   # stage 외 뭔가 파싱됨
            self._emit("progress", ev)

    def _kill_proc(self):
        p = self.proc
        if p is None or p.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                import signal
                os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        except Exception as e:
            logger.debug("kill 실패: %s", e)

    # ─── 전처리 4단계(single-GPU) ────────────────────────────────────────────
    def _preprocess(self, char: str, wav_dir: str, list_path: str, opt_dir: str, adv: dict):
        gpu = str(adv.get("gpu", 0))
        is_half = "True" if adv.get("is_half", True) else "False"
        base = {
            "inp_text": list_path, "inp_wav_dir": wav_dir,
            "exp_name": char, "opt_dir": opt_dir,
            "i_part": "0", "all_parts": "1",
            "_CUDA_VISIBLE_DEVICES": gpu, "is_half": is_half,
        }
        abs_opt = GSV_DIR / opt_dir

        # 1a: get-text → 2-name2text-0.txt 병합
        self._spawn("GPT_SoVITS/prepare_datasets/1-get-text.py",
                    {**base, "bert_pretrained_dir": BERT_DIR})
        self._merge_parts(abs_opt, "2-name2text", "txt", OUT_TEXT, header=None)
        if self.cancelled:
            raise _Cancelled()

        # 1b: get-hubert-wav32k
        self._spawn("GPT_SoVITS/prepare_datasets/2-get-hubert-wav32k.py",
                    {**base, "cnhubert_base_dir": CNHUBERT_DIR, "sv_path": SV_PATH})
        # 1b-Pro: get-sv (v2Pro 필수)
        self._spawn("GPT_SoVITS/prepare_datasets/2-get-sv.py",
                    {**base, "cnhubert_base_dir": CNHUBERT_DIR, "sv_path": SV_PATH})
        if self.cancelled:
            raise _Cancelled()

        # 1c: get-semantic → 6-name2semantic-0.tsv 병합(헤더 추가)
        self._spawn("GPT_SoVITS/prepare_datasets/3-get-semantic.py",
                    {**base, "pretrained_s2G": PRETRAIN_S2G, "s2config_path": S2_BASE_CFG})
        self._merge_parts(abs_opt, "6-name2semantic", "tsv", OUT_SEMANTIC,
                          header="item_name\tsemantic_audio")

    def _merge_parts(self, opt_dir: Path, stem: str, ext: str, out_name: str,
                     header: Optional[str]):
        """webui 의 part 병합 미러. single-GPU 라 part 는 -0 하나뿐."""
        lines: List[str] = [header] if header else []
        part = opt_dir / f"{stem}-0.{ext}"
        if part.exists():
            content = part.read_text(encoding="utf-8").strip("\n")
            if content:
                lines += content.split("\n")
            part.unlink()
        (opt_dir / out_name).write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ─── s1(GPT) 학습 ────────────────────────────────────────────────────────
    def _train_s1(self, char: str, opt_dir: str, adv: dict):
        import yaml
        with open(GSV_DIR / S1_BASE_CFG, encoding="utf-8") as f:
            data = yaml.load(f.read(), Loader=yaml.FullLoader)
        is_half = bool(adv.get("is_half", True))
        batch = int(adv.get("s1_batch", 8))
        if not is_half:
            data["train"]["precision"] = "32"
            batch = max(1, batch // 2)
        self._n_total_epoch = int(adv.get("s1_epochs", 15))
        data["train"]["batch_size"] = batch
        data["train"]["epochs"] = self._n_total_epoch
        data["pretrained_s1"] = PRETRAIN_S1
        data["train"]["save_every_n_epoch"] = int(adv.get("s1_save_every", 5))
        data["train"]["if_save_every_weights"] = bool(adv.get("if_save_every_weights", True))
        data["train"]["if_save_latest"] = bool(adv.get("if_save_latest", True))
        data["train"]["if_dpo"] = bool(adv.get("if_dpo", False))
        data["train"]["half_weights_save_dir"] = GPT_WEIGHT_DIR
        data["train"]["exp_name"] = char
        data["train_semantic_path"] = f"{opt_dir}/{OUT_SEMANTIC}"
        data["train_phoneme_path"] = f"{opt_dir}/{OUT_TEXT}"
        data["output_dir"] = f"{opt_dir}/logs_s1_{VERSION}"

        tmp = TEMP_DIR / f"tmp_s1_{self.job_id}.yaml"
        tmp.write_text(yaml.dump(data, default_flow_style=False, allow_unicode=True),
                       encoding="utf-8")
        gpu = str(adv.get("gpu", 0))
        self._spawn_train("GPT_SoVITS/s1_train.py",
                          ["--config_file", str(tmp)],
                          {"_CUDA_VISIBLE_DEVICES": gpu, "hz": "25hz"})

    # ─── s2(SoVITS) 학습 ─────────────────────────────────────────────────────
    def _train_s2(self, char: str, opt_dir: str, adv: dict):
        with open(GSV_DIR / S2_BASE_CFG, encoding="utf-8") as f:
            data = json.loads(f.read())
        is_half = bool(adv.get("is_half", True))
        batch = int(adv.get("s2_batch", 4))
        if not is_half:
            data["train"]["fp16_run"] = False
            batch = max(1, batch // 2)
        self._n_total_epoch = int(adv.get("s2_epochs", 8))
        s2_dir = opt_dir
        (GSV_DIR / f"{s2_dir}/logs_s2_{VERSION}").mkdir(parents=True, exist_ok=True)
        data["train"]["batch_size"] = batch
        data["train"]["epochs"] = self._n_total_epoch
        data["train"]["text_low_lr_rate"] = float(adv.get("text_low_lr_rate", 0.4))
        data["train"]["pretrained_s2G"] = PRETRAIN_S2G
        data["train"]["pretrained_s2D"] = PRETRAIN_S2D
        data["train"]["if_save_latest"] = bool(adv.get("if_save_latest", True))
        data["train"]["if_save_every_weights"] = bool(adv.get("if_save_every_weights", True))
        data["train"]["save_every_epoch"] = int(adv.get("s2_save_every", 4))
        data["train"]["gpu_numbers"] = str(adv.get("gpu", 0))
        data["train"]["grad_ckpt"] = bool(adv.get("grad_ckpt", False))
        data["train"]["lora_rank"] = int(adv.get("lora_rank", 32))
        data["model"]["version"] = VERSION
        data["data"]["exp_dir"] = data["s2_ckpt_dir"] = s2_dir
        data["save_weight_dir"] = SOVITS_WEIGHT_DIR
        data["name"] = char
        data["version"] = VERSION

        tmp = TEMP_DIR / f"tmp_s2_{self.job_id}.json"
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self._spawn_train("GPT_SoVITS/s2_train.py", ["--config", str(tmp)], {})

    def _spawn_train(self, script_rel: str, args: List[str], extra_env: Dict[str, str]):
        """학습 스크립트(argv 플래그 사용)를 실행하며 stdout 스트리밍."""
        if self.cancelled:
            raise _Cancelled()
        cmd = [PY_EXEC, str((GSV_DIR / script_rel))] + args
        self._log(f"$ {script_rel} {' '.join(args)}")
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.proc = subprocess.Popen(
            cmd, cwd=str(GSV_DIR), env=self._child_env(extra_env),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=creationflags,
        )
        for line in self.proc.stdout:
            line = line.rstrip("\n")
            if line:
                self._log(line)
                self._parse_progress(line)
            if self.cancelled:
                self._kill_proc()
                break
        rc = self.proc.wait()
        self.proc = None
        if self.cancelled:
            raise _Cancelled()
        if rc != 0:
            raise RuntimeError(f"{script_rel} 실패(exit {rc}). 로그를 확인하세요.")


class _Cancelled(Exception):
    """사용자 중지 — 러너에서 깔끔히 stopped 로 종료시키는 내부 신호."""
    pass
