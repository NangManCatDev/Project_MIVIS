import json
import random
import gradio as gr
from pathlib import Path

from pipeline.utils import (
    BASE_DIR, RAW_DIR, EXTRACTED_DIR, SEGMENTS_DIR, CLEANED_DIR,
    DATASET_DIR, TRANSCRIPTS_DIR,
    ensure_dirs, discover_files, get_audio_duration,
    VIDEO_EXTENSIONS, AUDIO_EXTENSIONS,
)
from pipeline.audio_extractor import run_extraction, check_ffmpeg
from pipeline.vad_segmenter import run_segmentation
from pipeline.noise_reducer import run_noise_reduction
from pipeline.transcriber import (
    run_transcription, load_transcripts, save_transcripts, LANGUAGE_DISPLAY,
)
from pipeline.dataset_formatter import build_dataset, validate_dataset


# ============================================================
# Gradio 핸들러 함수들
# ============================================================

def on_extract(speaker_name, sample_rate, progress=gr.Progress()):
    if not speaker_name.strip():
        return "⚠ 화자 이름을 입력해주세요."

    if not check_ffmpeg():
        return "⚠ ffmpeg가 설치되어 있지 않습니다. ffmpeg를 설치 후 PATH에 추가해주세요."

    raw_files = discover_files(RAW_DIR, VIDEO_EXTENSIONS | AUDIO_EXTENSIONS)
    if not raw_files:
        return f"⚠ raw/ 폴더에 파일이 없습니다.\n경로: {RAW_DIR}"

    def callback(current, total, name):
        progress((current, total), desc=f"추출 중: {name}")

    try:
        results = run_extraction(
            raw_dir=RAW_DIR,
            output_dir=EXTRACTED_DIR,
            sr=int(sample_rate),
            progress_callback=callback,
        )
        return (
            f"오디오 추출 완료!\n"
            f"- 입력 파일: {len(raw_files)}개\n"
            f"- 추출된 WAV: {len(results)}개\n"
            f"- 출력 경로: {EXTRACTED_DIR}"
        )
    except Exception as e:
        return f"오류 발생: {e}"


def on_segment(speaker_name, min_dur, max_dur, min_silence, threshold, progress=gr.Progress()):
    if not speaker_name.strip():
        return "⚠ 화자 이름을 입력해주세요.", None

    wav_files = discover_files(EXTRACTED_DIR, {".wav"})
    wav_files = [f for f in wav_files if SEGMENTS_DIR not in f.parents and CLEANED_DIR not in f.parents]
    if not wav_files:
        return "⚠ extracted_audio/ 폴더에 WAV 파일이 없습니다. 1단계를 먼저 실행해주세요.", None

    def callback(current, total, name):
        progress((current, total), desc=f"분할 중: {name}")

    try:
        segments = run_segmentation(
            input_dir=EXTRACTED_DIR,
            output_dir=SEGMENTS_DIR,
            speaker_name=speaker_name.strip(),
            min_duration=min_dur,
            max_duration=max_dur,
            min_silence_duration_ms=int(min_silence),
            threshold=threshold,
            progress_callback=callback,
        )

        if segments:
            durations = [get_audio_duration(s) for s in segments]
            preview_path = str(random.choice(segments))
            stats = (
                f"음성 분할 완료!\n"
                f"- 생성된 세그먼트: {len(segments)}개\n"
                f"- 평균 길이: {sum(durations)/len(durations):.1f}초\n"
                f"- 최소 길이: {min(durations):.1f}초\n"
                f"- 최대 길이: {max(durations):.1f}초\n"
                f"- 총 길이: {sum(durations)/60:.1f}분\n"
                f"- 출력 경로: {SEGMENTS_DIR}"
            )
            return stats, preview_path
        else:
            return "음성 구간이 감지되지 않았습니다.", None
    except Exception as e:
        return f"오류 발생: {e}", None


def on_denoise(prop_decrease, stationary, progress=gr.Progress()):
    wav_files = discover_files(SEGMENTS_DIR, {".wav"})
    if not wav_files:
        return "⚠ segments/ 폴더에 파일이 없습니다. 2단계를 먼저 실행해주세요.", None, None

    def callback(current, total, name):
        progress((current, total), desc=f"노이즈 제거 중: {name}")

    try:
        results = run_noise_reduction(
            input_dir=SEGMENTS_DIR,
            output_dir=CLEANED_DIR,
            prop_decrease=prop_decrease,
            stationary=stationary,
            progress_callback=callback,
        )

        if results:
            sample = random.choice(results)
            original = SEGMENTS_DIR / sample.name
            before_path = str(original) if original.exists() else None
            after_path = str(sample)
            return (
                f"노이즈 제거 완료!\n"
                f"- 처리된 파일: {len(results)}개\n"
                f"- 출력 경로: {CLEANED_DIR}"
            ), before_path, after_path
        else:
            return "처리할 파일이 없습니다.", None, None
    except Exception as e:
        return f"오류 발생: {e}", None, None


def on_transcribe(speaker_name, model_size, language_mode, progress=gr.Progress()):
    if not speaker_name.strip():
        return "⚠ 화자 이름을 입력해주세요.", None

    wav_files = discover_files(CLEANED_DIR, {".wav"})
    if not wav_files:
        return "⚠ cleaned/ 폴더에 파일이 없습니다. 3단계를 먼저 실행해주세요.", None

    language = None if language_mode == "자동 감지" else {
        "한국어": "ko", "영어": "en", "일본어": "ja"
    }.get(language_mode)

    def callback(current, total, name):
        progress((current, total), desc=f"전사 중: {name}")

    try:
        output_path = run_transcription(
            input_dir=CLEANED_DIR,
            output_path=TRANSCRIPTS_DIR / f"{speaker_name.strip()}_transcript.json",
            speaker_name=speaker_name.strip(),
            model_size=model_size,
            language=language,
            progress_callback=callback,
        )

        transcripts = load_transcripts(output_path)
        table_data = [
            [t["wav_path"], t["language"], t["text"]]
            for t in transcripts
        ]

        return (
            f"음성 인식 완료!\n"
            f"- 전사된 파일: {len(transcripts)}개\n"
            f"- 저장 경로: {output_path}"
        ), table_data
    except Exception as e:
        return f"오류 발생: {e}", None


def on_save_transcripts(speaker_name, table_data):
    if not speaker_name.strip():
        return "⚠ 화자 이름을 입력해주세요."

    if table_data is None or len(table_data) == 0:
        return "⚠ 저장할 전사 데이터가 없습니다."

    output_path = TRANSCRIPTS_DIR / f"{speaker_name.strip()}_transcript.json"
    transcripts = []

    for row in table_data:
        if len(row) >= 3:
            transcripts.append({
                "wav_path": row[0],
                "speaker": speaker_name.strip(),
                "language": row[1],
                "text": row[2],
                "detected_language_raw": row[1],
            })

    save_transcripts(transcripts, output_path)
    return f"수정사항 저장 완료! ({len(transcripts)}개 항목)"


def on_play_segment(table_data, evt: gr.SelectData):
    if table_data is None or evt.index[0] >= len(table_data):
        return None
    wav_name = table_data[evt.index[0]][0]
    wav_path = CLEANED_DIR / wav_name
    if wav_path.exists():
        return str(wav_path)
    return None


def on_build_dataset(speaker_name, progress=gr.Progress()):
    if not speaker_name.strip():
        return "⚠ 화자 이름을 입력해주세요.", None

    transcript_path = TRANSCRIPTS_DIR / f"{speaker_name.strip()}_transcript.json"
    if not transcript_path.exists():
        return "⚠ 전사 파일이 없습니다. 4단계를 먼저 실행해주세요.", None

    try:
        progress(0.3, desc="데이터셋 생성 중...")
        list_path = build_dataset(
            transcript_json_path=transcript_path,
            audio_source_dir=CLEANED_DIR,
            dataset_dir=DATASET_DIR,
            speaker_name=speaker_name.strip(),
        )

        progress(0.7, desc="데이터셋 검증 중...")
        stats = validate_dataset(list_path, base_dir=BASE_DIR)

        result_text = f"GPT-SoVITS 데이터셋 생성 완료!\n\n"
        result_text += f"- .list 파일: {list_path}\n"
        result_text += f"- 전체 항목: {stats.get('total', 0)}개\n"
        result_text += f"- 유효 항목: {stats.get('valid', 0)}개\n"
        result_text += f"- 무효 항목: {stats.get('invalid', 0)}개\n"

        if "duration" in stats:
            d = stats["duration"]
            result_text += f"\n음성 통계:\n"
            result_text += f"- 총 길이: {d['total_minutes']}분\n"
            result_text += f"- 평균 길이: {d['mean_seconds']}초\n"
            result_text += f"- 최소/최대: {d['min_seconds']}초 / {d['max_seconds']}초\n"

        if stats.get("language_counts"):
            result_text += f"\n언어 분포:\n"
            for lang, count in stats["language_counts"].items():
                display = LANGUAGE_DISPLAY.get(lang, lang)
                result_text += f"- {display}: {count}개\n"

        if stats.get("errors"):
            result_text += f"\n경고 ({len(stats['errors'])}개):\n"
            for err in stats["errors"][:5]:
                result_text += f"  - {err}\n"

        progress(1.0, desc="완료")
        return result_text, str(list_path)
    except Exception as e:
        return f"오류 발생: {e}", None


def on_full_pipeline(speaker_name, sample_rate, min_dur, max_dur, min_silence,
                     threshold, prop_decrease, stationary, model_size,
                     language_mode, progress=gr.Progress()):
    if not speaker_name.strip():
        return "⚠ 화자 이름을 입력해주세요."

    log_lines = []

    def log(msg):
        log_lines.append(msg)

    # 1단계: 오디오 추출
    log("=" * 50)
    log("[1/5] 오디오 추출 시작...")
    try:
        def cb1(c, t, n):
            progress((c + 0 * t, t * 5), desc=f"[1/5] 추출 중: {n}")

        results1 = run_extraction(RAW_DIR, EXTRACTED_DIR, int(sample_rate), cb1)
        log(f"  완료: {len(results1)}개 파일 추출")
    except Exception as e:
        log(f"  오류: {e}")
        return "\n".join(log_lines)

    # 2단계: 음성 분할
    log("[2/5] 음성 구간 분할 시작...")
    try:
        def cb2(c, t, n):
            progress((c + 1 * t, t * 5), desc=f"[2/5] 분할 중: {n}")

        results2 = run_segmentation(
            EXTRACTED_DIR, SEGMENTS_DIR, speaker_name.strip(),
            min_dur, max_dur, int(min_silence), threshold, cb2,
        )
        log(f"  완료: {len(results2)}개 세그먼트 생성")
    except Exception as e:
        log(f"  오류: {e}")
        return "\n".join(log_lines)

    # 3단계: 노이즈 제거
    log("[3/5] 노이즈 제거 시작...")
    try:
        def cb3(c, t, n):
            progress((c + 2 * t, t * 5), desc=f"[3/5] 노이즈 제거 중: {n}")

        results3 = run_noise_reduction(SEGMENTS_DIR, CLEANED_DIR, prop_decrease, stationary, cb3)
        log(f"  완료: {len(results3)}개 파일 처리")
    except Exception as e:
        log(f"  오류: {e}")
        return "\n".join(log_lines)

    # 4단계: 음성 인식
    log("[4/5] 음성 인식 시작...")
    try:
        language = None if language_mode == "자동 감지" else {
            "한국어": "ko", "영어": "en", "일본어": "ja"
        }.get(language_mode)

        def cb4(c, t, n):
            progress((c + 3 * t, t * 5), desc=f"[4/5] 전사 중: {n}")

        transcript_path = run_transcription(
            CLEANED_DIR,
            TRANSCRIPTS_DIR / f"{speaker_name.strip()}_transcript.json",
            speaker_name.strip(), model_size, language, cb4,
        )
        transcripts = load_transcripts(transcript_path)
        log(f"  완료: {len(transcripts)}개 전사")
    except Exception as e:
        log(f"  오류: {e}")
        return "\n".join(log_lines)

    # 5단계: 데이터셋 생성
    log("[5/5] 데이터셋 생성 시작...")
    try:
        progress((4, 5), desc="[5/5] 데이터셋 생성 중...")
        list_path = build_dataset(
            transcript_path, CLEANED_DIR, DATASET_DIR, speaker_name.strip(),
        )
        stats = validate_dataset(list_path, BASE_DIR)
        log(f"  완료: {stats.get('valid', 0)}개 항목 생성")

        if "duration" in stats:
            log(f"  총 음성 길이: {stats['duration']['total_minutes']}분")
    except Exception as e:
        log(f"  오류: {e}")
        return "\n".join(log_lines)

    log("=" * 50)
    log("전체 파이프라인 완료!")
    log(f"결과 파일: {list_path}")
    progress(1.0, desc="완료!")

    return "\n".join(log_lines)


# ============================================================
# Gradio UI 구성
# ============================================================

def create_ui():
    ensure_dirs()

    with gr.Blocks(
        title="음성 데이터셋 생성기 (GPT-SoVITS)",
        theme=gr.themes.Soft(),
    ) as app:

        gr.Markdown("# 음성 데이터셋 생성기\nGPT-SoVITS 파인튜닝을 위한 전처리 파이프라인")

        # 공통 설정
        with gr.Row():
            speaker_name = gr.Textbox(
                label="화자 이름",
                placeholder="예: javis",
                value="speaker",
                scale=2,
            )
            whisper_model = gr.Dropdown(
                label="Whisper 모델 크기",
                choices=["tiny", "base", "small", "medium", "large-v3"],
                value="large-v3",
                scale=1,
            )

        # ---- 1단계: 오디오 추출 ----
        with gr.Tab("1단계: 오디오 추출"):
            gr.Markdown(
                "영상(mp4, mkv 등) 및 오디오 파일(mp3, flac 등)에서 WAV를 추출합니다.\n"
                f"**입력 폴더:** `{RAW_DIR}`"
            )
            sample_rate = gr.Number(label="샘플레이트 (Hz)", value=16000, precision=0)
            btn_extract = gr.Button("오디오 추출 시작", variant="primary")
            log_extract = gr.Textbox(label="결과", lines=5, interactive=False)

            btn_extract.click(
                on_extract,
                inputs=[speaker_name, sample_rate],
                outputs=[log_extract],
            )

        # ---- 2단계: 음성 구간 분리 ----
        with gr.Tab("2단계: 음성 구간 분리 (VAD)"):
            gr.Markdown("VAD(Voice Activity Detection)를 사용하여 음성 구간을 3~10초 클립으로 분할합니다.")
            with gr.Row():
                min_dur = gr.Slider(1.0, 5.0, value=3.0, step=0.5, label="최소 길이 (초)")
                max_dur = gr.Slider(5.0, 15.0, value=10.0, step=0.5, label="최대 길이 (초)")
            with gr.Row():
                min_silence = gr.Slider(100, 1000, value=300, step=50, label="최소 무음 길이 (ms)")
                vad_threshold = gr.Slider(0.1, 0.9, value=0.5, step=0.05, label="VAD 감도")
            btn_segment = gr.Button("음성 분리 시작", variant="primary")
            log_segment = gr.Textbox(label="결과", lines=7, interactive=False)
            audio_preview_seg = gr.Audio(label="미리듣기 (랜덤 세그먼트)", type="filepath")

            btn_segment.click(
                on_segment,
                inputs=[speaker_name, min_dur, max_dur, min_silence, vad_threshold],
                outputs=[log_segment, audio_preview_seg],
            )

        # ---- 3단계: 노이즈 제거 ----
        with gr.Tab("3단계: 노이즈 제거"):
            gr.Markdown("분할된 오디오 클립에서 배경 노이즈를 제거합니다.")
            with gr.Row():
                prop_decrease = gr.Slider(
                    0.0, 1.0, value=0.8, step=0.05,
                    label="노이즈 제거 강도 (0=없음, 1=최대)",
                )
                stationary_check = gr.Checkbox(label="정적 노이즈 모드", value=False)
            btn_denoise = gr.Button("노이즈 제거 시작", variant="primary")
            log_denoise = gr.Textbox(label="결과", lines=4, interactive=False)
            with gr.Row():
                audio_before = gr.Audio(label="원본", type="filepath")
                audio_after = gr.Audio(label="노이즈 제거 후", type="filepath")

            btn_denoise.click(
                on_denoise,
                inputs=[prop_decrease, stationary_check],
                outputs=[log_denoise, audio_before, audio_after],
            )

        # ---- 4단계: 음성 인식 ----
        with gr.Tab("4단계: 음성 인식 (STT)"):
            gr.Markdown(
                "Whisper를 사용하여 오디오를 텍스트로 변환합니다.\n"
                "결과 테이블에서 직접 수정 후 '수정사항 저장'을 클릭하세요."
            )
            language_mode = gr.Dropdown(
                label="언어 설정",
                choices=["자동 감지", "한국어", "영어", "일본어"],
                value="자동 감지",
            )
            btn_transcribe = gr.Button("음성 인식 시작", variant="primary")
            log_transcribe = gr.Textbox(label="결과", lines=3, interactive=False)
            transcript_table = gr.Dataframe(
                headers=["파일명", "언어", "텍스트"],
                datatype=["str", "str", "str"],
                interactive=True,
                label="전사 결과 (클릭하여 재생, 직접 편집 가능)",
                wrap=True,
            )
            with gr.Row():
                btn_save_transcript = gr.Button("수정사항 저장", variant="secondary")
                save_status = gr.Textbox(label="저장 상태", interactive=False, scale=2)
            audio_play_segment = gr.Audio(label="선택한 세그먼트 재생", type="filepath")

            btn_transcribe.click(
                on_transcribe,
                inputs=[speaker_name, whisper_model, language_mode],
                outputs=[log_transcribe, transcript_table],
            )
            btn_save_transcript.click(
                on_save_transcripts,
                inputs=[speaker_name, transcript_table],
                outputs=[save_status],
            )
            transcript_table.select(
                on_play_segment,
                inputs=[transcript_table],
                outputs=[audio_play_segment],
            )

        # ---- 5단계: 데이터셋 생성 ----
        with gr.Tab("5단계: 데이터셋 생성"):
            gr.Markdown(
                "전사 결과를 GPT-SoVITS 포맷으로 변환합니다.\n"
                "출력: `dataset/{화자이름}/` 폴더 + `{화자이름}.list` 파일"
            )
            btn_build = gr.Button("GPT-SoVITS 데이터셋 생성", variant="primary")
            log_build = gr.Textbox(label="결과", lines=15, interactive=False)
            file_download = gr.File(label=".list 파일 다운로드")

            btn_build.click(
                on_build_dataset,
                inputs=[speaker_name],
                outputs=[log_build, file_download],
            )

        # ---- 전체 파이프라인 ----
        with gr.Tab("전체 파이프라인"):
            gr.Markdown(
                "**모든 단계를 순서대로 실행합니다.**\n\n"
                "위 탭들의 설정값이 그대로 적용됩니다. "
                "raw/ 폴더에 파일을 넣은 후 실행하세요."
            )
            btn_full = gr.Button("전체 파이프라인 실행", variant="primary", size="lg")
            log_full = gr.Textbox(label="실행 로그", lines=20, interactive=False)

            btn_full.click(
                on_full_pipeline,
                inputs=[
                    speaker_name, sample_rate, min_dur, max_dur, min_silence,
                    vad_threshold, prop_decrease, stationary_check, whisper_model,
                    language_mode,
                ],
                outputs=[log_full],
            )

    return app


if __name__ == "__main__":
    app = create_ui()
    app.launch(
        server_name="0.0.0.0",
        server_port=7860,
        share=False,
        inbrowser=True,
    )
