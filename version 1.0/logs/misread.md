# Camera Interface 구조 위험 요소 기록

작성일: 2026-06-30

범위: `C:\Users\abc20\Desktop\camera interface` 현재 폴더 전체 구조를 기준으로 확인한 위험 요소.

목적: 이 파일은 당장 고친 내용이 아니라, 이후 작업자가 구조를 오해하거나 기존 동작을 깨뜨릴 수 있는 지점을 기록한다. 코드 수정 전에 이 파일을 먼저 읽고, 실제 파일/검증 결과로 다시 확인해야 한다.

## 전체 구조 요약

현재 구조는 아래 책임으로 나뉜다.

```text
Camera/
  camera input/       # 데스크톱 카메라 UI, 카메라 장치, 오버레이, 런타임 오디오 연결
  motion detector/    # 모션/사람/비사람/얼굴 세부 증거 생성
  motion analyzer/    # 현재는 루트 analyzer 호환 wrapper

Audio/
  Mike inputer/       # 마이크 장치 선택, 라이브 입력, WAV 기록
  audio detector/     # PCM 청크에서 오디오 벡터 생성
  audio analyzer/     # 현재는 루트 analyzer 호환 wrapper

Transform/            # rowData WAV -> filteringData WAV 음성 보정
analyzer/             # 저장된 카메라/오디오 증거 분석, 동기화, 학습 산출물 생성
data/                 # 원본/아카이브 JSONL, 원본 WAV, 필터 WAV, sample task, runtime task, training data
logs/                 # 날짜별 작업 기록
```

현재 핵심 흐름은 다음과 같다.

```text
camera/audio input
-> camera/audio detector
-> data/camera-audio-pairs.jsonl + data/rowData
-> Transform -> data/filteringData
-> analyzer
-> detector profiles / model weights / data/runtimeTasks / data/trainingData
```

## 해결된 부분

아래 항목은 실제 코드, 문서, verifier, live camera/audio test 기준으로 해결한 위험 요소다.

### 1. 해결됨 - `data/rowData`가 원본 WAV와 런타임 `.task` 패키지를 함께 가지던 문제

- 조치: runtime detector `.task` 저장 위치를 `data/rowData`에서 `data/runtimeTasks`로 분리했다.
- 변경 파일:
  - `analyzer/training_pipeline.py`
  - `analyzer/run_realtime_pipeline.py`
  - `Camera/motion detector/motion_tracker_feature.py`
  - `Audio/audio detector/audio_detector_feature.py`
  - `analyzer/verify_training_pipeline.py`
  - `analyzer/verify_realtime_pipeline.py`
  - `data/README.md`
  - `data/rowData/README.md`
  - `data/runtimeTasks/README.md`
  - `Camera/motion detector/README.md`
- 실제 파일 조치: 기존 `data/rowData/camera-audio-detector-*.task` 파일을 `data/runtimeTasks`로 이동했다.
- 검증: `data/rowData`의 `.task` 파일 수가 0개임을 확인했다.
- 재발 방지: training pipeline verifier가 `folder_contract.runtime_detector_tasks == "data/runtimeTasks"`를 검증한다.

### 2. 해결됨 - `SampleData`의 pretrained `.task`와 runtime detector `.task` 의미 혼동

- 조치: pretrained/sample task는 `data/SampleData`, app-created detector task는 `data/runtimeTasks`로 명확히 분리했다.
- 변경 파일:
  - `data/SampleData/README.md`
  - `data/runtimeTasks/README.md`
  - `data/README.md`
  - `Camera/motion detector/README.md`
- 현재 계약:
  - `data/SampleData/face_landmarker.task`: 외부 pretrained MediaPipe Face Landmarker 모델.
  - `data/runtimeTasks/camera-audio-detector-*.task`: analyzer/training이 만든 app runtime detector 패키지.
- 검증: motion/audio detector default task loader가 `data/runtimeTasks/camera-audio-detector-latest.task`를 보도록 변경하고 verifier를 통과했다.

### 3. 해결됨 - profile JSON에 임시 디렉터리 경로가 남던 문제

- 조치: `analyzer/run_realtime_pipeline.py`가 analyzer/profile/model/task 출력 경로를 주입받을 수 있게 바꿨다.
- 이유: 기존 realtime verifier가 temp 입력으로 실제 `motion_profile.json`, `audio_profile.json`, training artifact를 갱신할 수 있었다.
- 변경 파일:
  - `analyzer/run_realtime_pipeline.py`
  - `analyzer/verify_realtime_pipeline.py`
- 실제 갱신: `analyzer/analyze_camera_audio.py`와 `analyzer/training_pipeline.py`를 실제 workspace 데이터 기준으로 다시 실행했다.
- 검증:
  - `Camera/motion detector/motion_profile.json`
  - `Audio/audio detector/audio_profile.json`
  - `Transform/audio_transform_profile.json`
  - `analyzer/training_artifacts/training_manifest.json`
  에서 `AppData\Local\Temp` 경로가 더 이상 검색되지 않는다.
- 재발 방지: `analyzer/verify_realtime_pipeline.py`는 모든 profile/model/task 산출물을 temp 경로로 보내도록 수정됐다.

### 4. 해결됨 - `data/camera-audio-pairs.jsonl`이 원본 증거와 학습 출력 역할을 동시에 하던 문제

- 조치: runtime evidence와 normalized training output을 분리했다.
- 현재 계약:
  - 원본 append-only runtime evidence: `data/camera-audio-pairs.jsonl`
  - 회전된 원본 evidence: `data/pairArchives/camera-audio-pairs-*.jsonl`
  - 학습용 정규화 출력: `data/trainingData/camera-audio-training-pairs.jsonl`
- 변경 파일:
  - `analyzer/training_pipeline.py`
  - `analyzer/run_realtime_pipeline.py`
  - `analyzer/paired_data_io.py`
  - `analyzer/README.md`
  - `data/trainingData/README.md`
- 재발 방지: `analyzer/paired_data_io.py`의 `write_two_line_pairs()`가 기본 runtime evidence 파일을 직접 rewrite하려 하면 예외를 발생시킨다.
- 검증: `analyzer/training_pipeline.py` 실행 후 `analyzer/training_artifacts/training_manifest.json`의 `paired_data_path`가 `data/trainingData/camera-audio-training-pairs.jsonl`을 가리키는 것을 확인했다.

### 5. 해결됨 - runtime JSONL 파일 크기 증가 문제

- 조치: `analyzer/paired_data_io.py`에 active runtime pair JSONL 회전 기능과 archive 포함 reader를 추가했다.
- 현재 계약:
  - active writer는 `data/camera-audio-pairs.jsonl`에 append한다.
  - active 파일이 기본 12 MiB를 넘으면 `data/pairArchives/camera-audio-pairs-YYYYMMDD-HHMMSS.jsonl`로 이동한다.
  - analyzer reader는 archive 파일들과 active 파일을 함께 읽는다.
  - `CAMERA_INTERFACE_PAIR_JSONL_MAX_BYTES=0`이면 회전을 비활성화할 수 있다.
- 실제 파일 조치: 기존 약 12.9MB `data/camera-audio-pairs.jsonl`을 `data/pairArchives/camera-audio-pairs-20260630-192611.jsonl`로 이동하고, active 파일은 0바이트 새 파일로 만들었다.
- 변경 파일:
  - `analyzer/paired_data_io.py`
  - `analyzer/run_realtime_pipeline.py`
  - `analyzer/README.md`
  - `data/pairArchives/README.md`
- 검증:
  - archive 파일 존재 확인.
  - live-test 이후 active `data/camera-audio-pairs.jsonl` 크기 1579378바이트 확인.
  - analyzer/training이 archive 포함 상태에서 `sync_pairs=1853`, `pairs=1853`으로 실행되는 것을 확인했다.

### 6. 해결됨 - root `analyzer`와 legacy analyzer wrapper 공존 문제

- 조치: legacy analyzer 파일을 명시적인 compatibility delegate로 고정했다.
- 변경 파일:
  - `Camera/motion analyzer/analyze_track_data.py`
  - `Audio/audio analyzer/analyze_audio_data.py`
  - `Camera/motion analyzer/verify_motion_analyzer.py`
  - `Audio/audio analyzer/verify_audio_analyzer.py`
  - `Camera/motion analyzer/README.md`
  - `Audio/audio analyzer/README.md`
- 현재 계약:
  - wrapper는 `WRAPPER_MODE="compatibility_delegate"`를 노출한다.
  - wrapper는 root `analyzer/motion_analysis.py`, `analyzer/audio_analysis.py`의 delegated symbol만 forwarding한다.
  - 새 analyzer 동작은 root `analyzer`에 추가해야 한다.
- 재발 방지: wrapper verifier가 wrapper 함수가 root analyzer 함수와 같은 객체인지 확인한다.

### 7. 해결됨 - `Camera/camera input`의 오디오 녹음 책임이 숨겨져 있던 문제

- 조치: camera overlay audio capture contract를 코드와 README에 명시했다.
- 변경 파일:
  - `Camera/camera input/desktop_camera_app.py`
  - `Camera/camera input/verify_profile_automation.py`
  - `Camera/camera input/README.md`
- 현재 계약:
  - `camera_audio_capture_contract()`가 `camera_motion_overlay_audio` 모드를 반환한다.
  - recording switch는 motion overlay checkbox다.
  - WAV output은 `data/rowData`다.
  - detector output은 `data/camera-audio-pairs.jsonl`이다.
  - detector context는 `collection_mode="motion_overlay"`와 `record_all_chunks=true`를 사용한다.
- 재발 방지: `verify_profile_automation.py`가 camera capture contract를 검증한다.

### 8. 해결됨 - `Audio/Mike inputer`와 camera overlay 녹음 경로 혼동 문제

- 조치: standalone Mike Inputer capture contract를 코드와 README에 명시했고, 저장 위치를 문서 계약과 맞췄다.
- 변경 파일:
  - `Audio/Mike inputer/desktop_mike_app.py`
  - `Audio/Mike inputer/verify_mike_inputer.py`
  - `Audio/Mike inputer/README.md`
- 현재 계약:
  - `mike_inputer_capture_contract()`가 `standalone_microphone` 모드를 반환한다.
  - recording switch는 manual record button이다.
  - WAV output은 `data/rowData`다.
  - standalone detector는 기본 off이고 `AUDIO_INTERFACE_DETECTOR_ENABLED=1`일 때만 켜진다.
  - standalone path는 `record_all_chunks=false`다.
- 추가 수정: 기존 코드의 standalone 기본 WAV 저장 위치가 `Audio/audio data`였으므로 `data/rowData`로 바로잡았다.
- 재발 방지: `verify_mike_inputer.py`가 contract와 실제 `AUDIO_DATA_DIR`를 검증한다.

### 9. 해결됨 - `record_all_chunks=true`로 인한 audio vector 의미 혼동

- 조치: audio analyzer/profile/training output에 total, confirmed speech, overlay observation 의미를 분리해 기록했다.
- 변경 파일:
  - `analyzer/audio_analysis.py`
  - `analyzer/training_pipeline.py`
  - `analyzer/verify_audio_analysis.py`
  - `Audio/audio analyzer/verify_audio_analyzer.py`
  - `Audio/audio detector/README.md`
  - `analyzer/README.md`
- 현재 계약:
  - `Audio/audio detector/audio_profile.json`에는 `interpretation` block이 있다.
  - `analyzer/training_artifacts/training_manifest.json`에는 `audio_interpretation` block이 있다.
  - `overlay_observations_are_not_confirmed_speech=true`가 명시된다.
  - threshold learning은 confirmed speech만 사용한다.
- 실제 현재 값:
  - `total_audio_vectors=2781`
  - `confirmed_speech_vectors=377`
  - `overlay_observation_vectors=2404`
- 재발 방지: root/legacy audio analyzer verifier가 interpretation block을 검증한다.

### 10. 해결됨 - sync가 `timestamp_monotonic_ns`와 session id에 의존하는 문제

- 조치: analyzer/training pipeline에 sync validation을 추가했다.
- 변경 파일:
  - `analyzer/analyze_camera_audio.py`
  - `analyzer/training_pipeline.py`
  - `analyzer/verify_camera_audio_analyzer.py`
  - `analyzer/verify_training_pipeline.py`
  - `analyzer/README.md`
- 현재 계약:
  - sync eligible record는 `timestamp_monotonic_ns > 0`과 non-empty `session_id`를 모두 가져야 한다.
  - analyzer profile에는 `sync_validation.motion`과 `sync_validation.audio`가 기록된다.
  - training manifest에도 `sync_validation`이 기록된다.
- 실제 현재 값:
  - motion eligible 1853, invalid 0
  - audio eligible 2781, invalid 0
  - missing timestamp 0
  - missing session id 0
- 재발 방지: training verifier가 의도적으로 timestamp/session이 빠진 record를 넣고 invalid count가 증가하는지 검증한다.

### 11. 해결됨 - 여러 motion track이 같은 audio chunk와 매칭될 수 있던 문제

- 위험: 한 프레임에 여러 track이 있으면 같은 audio record가 여러 pair에 반복될 수 있었다.
- 조치: `analyzer/training_pipeline.py`에 `audio_record_key()`와 `paired_audio_reuse_summary()`를 추가했다.
- 구현 결과: `training_manifest.json`의 `pair_quality.audio_reuse`가 paired sample 수, unique audio record 수, 재사용 audio record 수, max reuse, reuse rate, track/unique-audio ratio를 기록한다.
- 실제 현재 값: paired 1853, unique audio 287, reused audio 271, max reuse 20, reuse rate 0.845116, status `reused_audio_records_observed`.
- 검증: `analyzer/verify_training_pipeline.py`가 의도적으로 3개 motion record를 1개 audio chunk에 매칭해 `max_audio_record_reuse=3`과 `status=reused_audio_records_observed`를 확인한다.

### 12. 해결됨 - analyzer/training pipeline이 runtime artifact를 직접 갱신하던 문제

- 위험: analyzer 실행만으로 profile, model weights, runtime `.task`가 바뀌어 산출물 버전 추적이 어려웠다.
- 조치: analyzer profile/feedback, training manifest, model weight JSON, runtime `.task` payload에 `artifact_version.artifact_run_id`와 `generated_at`을 기록한다.
- 구현 결과: analyzer 산출물은 `analyze-*`, training 산출물은 `train-*` run id를 가진다. runtime artifact 경로도 manifest/profile에 남는다.
- 실제 현재 값: `analyzer/camera_audio_profile.json`은 `analyze-32697d32`, `analyzer/training_artifacts/training_manifest.json`은 `train-aa8795b9`를 기록했다.
- 검증: `analyzer/verify_camera_audio_analyzer.py`와 `analyzer/verify_training_pipeline.py`가 profile, feedback, model, `.task`의 artifact id 연결을 확인한다.

### 13. 해결됨 - 자동 analyzer 주기 설명이 파일마다 다르게 보이던 문제

- 위험: README 일부는 60초/45초를 설명했고, 실제 코드는 300초/120초를 사용했다.
- 조치: `Camera/camera input/README.md`의 기본값을 `300`초 interval, `120`초 timeout으로 수정했다.
- 구현 결과: `desktop_camera_app.py`에 `auto_analyze_schedule_contract()`를 추가해 runner, env 이름, 기본값, 최소 interval, shutdown force run 계약을 코드에서 조회할 수 있게 했다.
- 검증: `Camera/camera input/verify_profile_automation.py`가 기본 interval 300초, timeout 120초, shutdown force run 계약을 확인한다.

### 14. 해결됨 - realtime pipeline source snapshot이 mtime/size/count 중심이던 문제

- 위험: 같은 크기로 내용만 바뀐 source를 `no_source_change`로 오판할 수 있었다.
- 조치: `analyzer/run_realtime_pipeline.py`의 `source_snapshot()`에 파일별 SHA-256과 통합 `content_hash`를 추가했다.
- 구현 결과: `should_run()`은 mtime/size/count보다 `content_hash`를 먼저 비교하고, 내용이 바뀌면 `source_hash_changed`로 재실행한다.
- 실제 현재 값: `analyzer/realtime_pipeline_state.json`의 마지막 source snapshot은 `content_hash`를 포함하고 `legacy_session_files_included=false`이다.
- 검증: `analyzer/verify_realtime_pipeline.py`가 같은 byte 길이로 audio JSONL 내용을 바꾼 뒤 `source_hash_changed` 재실행을 확인한다.

### 15. 해결됨 - `SOURCE_PATTERNS`에 legacy 파일명이 기본 source처럼 남아 있던 문제

- 위험: legacy `track-session-*.jsonl`, `audio-session-*.jsonl` 파일이 root pair JSONL과 함께 중복 source가 될 수 있었다.
- 조치: legacy pattern을 `LEGACY_SOURCE_PATTERNS`로 분리하고 realtime pipeline 기본 source scan에서는 제외했다.
- 구현 결과: `run_realtime_pipeline.py`는 기본적으로 root pair JSONL, pair archives, raw WAV만 감시한다. legacy split JSONL 재처리는 `--include-legacy-session-files`를 명시해야 한다.
- 검증: `analyzer/verify_realtime_pipeline.py`가 기본 snapshot에서 legacy 파일이 빠지는 것과 opt-in snapshot에서 legacy 파일이 포함되는 것을 모두 확인한다.

### 16. 해결됨 - `run_realtime_pipeline.py`와 `training_pipeline.py`의 중복 default path 선언 문제

- 위험: 같은 상수가 파일 안에서 두 번 선언되어 실제 최종값을 혼동할 수 있었다.
- 조치: `analyzer/training_pipeline.py`와 `analyzer/run_realtime_pipeline.py`의 `DEFAULT_PAIRED_DATA_PATH` 중복 선언을 정리했다.
- 구현 결과: 각 파일의 paired data 기본 경로 선언은 1회만 남고, `DEFAULT_TRACK_DATA_DIR`와 `DEFAULT_AUDIO_DATA_DIR`는 그 단일 값을 참조한다.
- 검증: `analyzer/verify_training_pipeline.py`와 `analyzer/verify_realtime_pipeline.py`가 `DEFAULT_PAIRED_DATA_PATH =` 선언 횟수 1회를 확인한다.

### 17. 해결됨 - `sys.path.insert()`로 폴더 간 import를 연결하던 문제

- 위험: 실행 위치나 같은 이름의 모듈에 따라 잘못된 모듈을 import할 수 있었다.
- 조치: camera app, live-test, Mike inputer, motion analyzer verifier, root motion verifier, GPU verifier의 `sys.path.insert()`를 제거하고 파일 경로 기반 `importlib.util.spec_from_file_location()` 로딩으로 교체했다.
- 구현 결과: 내부 의존 모듈은 필요한 경우 `sys.modules`에 명시 등록해 기존 직접 실행 경로를 보존한다.
- 검증: `Camera/camera input/verify_profile_automation.py`가 대상 파일들에 `sys.path.insert`가 남아 있지 않은지 확인한다. motion analyzer, root motion analyzer, Mike inputer, GPU verifier 직접 실행도 통과했다.

### 18. 해결됨 - dependency missing fallback이 기능 축소를 정상 동작처럼 보이게 하던 문제

- 위험: OpenCV, sounddevice, detector dependency가 빠져도 UI 일부가 계속 실행되어 full readiness처럼 보일 수 있었다.
- 조치: `Camera/camera input/desktop_camera_app.py`에 `dependency_readiness_report()`를 추가했다.
- 구현 결과: camera OpenCV, motion tracker/NumPy, sounddevice, audio detector, GPU default 상태를 `ready` 또는 `reduced` 계약으로 구분한다. fallback은 `fallbacks_are_reduced_functionality=true`로 고정했다.
- 검증: `Camera/camera input/verify_profile_automation.py`가 readiness schema와 dependency 상태, GPU 기본 off 계약을 확인한다.

### 19. 해결됨 - GPU 관련 파일이 있어도 기본 runtime은 GPU를 쓰지 않는 문제

- 위험: GPU/ONNX 관련 파일 존재만으로 기본 detector가 GPU 기반이라고 오해할 수 있었다.
- 조치: fallback `MotionSettings`의 GPU 기본값을 실제 runtime과 같이 `false`로 맞추고, `gpu_assist.py` status에 `default_runtime_enabled=false`, `requires_explicit_enable=true`, `gpu_doctor_required_for_gpu_claim=true`를 추가했다.
- 구현 결과: GPU doctor는 GPU provider 준비 상태와 별개로 기본 runtime GPU 사용 여부를 명시한다.
- 검증: `Camera/motion detector/verify_motion_core.py`가 기본 `MotionSettings`의 GPU/ONNX off를 확인하고, `Camera/motion detector/verify_gpu_assist.py`가 GPU default runtime contract를 확인한다.

### 20. 해결됨 - `person_detector.onnx` 존재가 default object/person recognition을 보장하지 않는 문제

- 위험: 모델 파일이 있으면 기본 객체/사람 검출이 확정 detector-backed 결과라고 오해할 수 있었다.
- 조치: `motion_tracker_feature.py`의 saved vector `primary_label`에 `final_detector_backed=false`와 `requires_detector_for_final_label=true`를 추가했다.
- 구현 결과: default `object_label`은 `motion_v1_shape` gate 결과임을 벡터 자체가 표시한다. `v2_2_object.coco_hint.requires_detector_for_final_label=true`도 verifier가 유지한다.
- 검증: `Camera/motion detector/verify_motion_core.py`가 person/non_person track 모두에서 label 불확실성 필드를 확인한다.

### 21. 해결됨 - face/landmark 용어가 실제 정밀 landmark처럼 보이던 문제

- 위험: `v2_1_body_parts`, `v3_face_parts`, `iris`, `mouth`, `lips` 같은 이름이 실제 pose/face landmark처럼 보일 수 있었다.
- 조치: `analyzer/motion_analysis.py`가 `motion_profile.json`에 `face_precision` 요약을 기록하도록 했다.
- 구현 결과: profile에는 precision별 count, source별 count, actual face detection count/rate, `requires_precision_fields`, `requires_actual_face_detection_field`가 남는다.
- 실제 현재 값: v3 face part 505개, actual face/eye ROI 61개, estimated proportional ROI 330개, unknown 114개, actual detection rate 0.120792.
- 검증: root/legacy motion analyzer verifier가 `face_precision.precision_counts`와 `actual_face_detection_count`를 확인한다.

### 22. 해결됨 - MediaPipe sample model 존재가 runtime 실행처럼 보이던 문제

- 위험: `data/SampleData/face_landmarker.task`만 보고 MediaPipe Face Landmarker가 자동 실행된다고 오해할 수 있었다.
- 조치: `analyzer/motion_analysis.py`가 `mediapipe_face_landmarker` runtime contract를 profile에 기록하도록 했다.
- 구현 결과: sample model 존재, Python `mediapipe` dependency availability, default enabled 여부, required setting, latency check 필요 여부, sample model presence가 runtime activation이 아님을 명시한다.
- 실제 현재 값: sample model exists=true, mediapipe dependency available=false, default enabled=false, status=`not_ready`.
- 검증: root/legacy motion analyzer verifier가 sample model presence와 runtime activation 분리를 확인한다.

### 23. 해결됨 - live callback 경로와 offline transform/analyzer 경로 목적 혼동 문제

- 위험: filtered WAV 품질 개선이 live detector 입력을 직접 바꾸는 것처럼 보일 수 있었다.
- 조치: `Audio/audio detector/audio_detector_feature.py`의 audio vector에 `processing_contract`를 추가했고, `analyzer/audio_analysis.py`의 audio profile에도 같은 목적 계약을 기록했다.
- 구현 결과: live detection path는 raw PCM16 microphone chunks이고, filtered WAV는 offline analyzer/review quality evidence이며 live PCM detection을 대체하지 않는다고 명시된다.
- 검증: audio detector verifier, root audio analyzer verifier, legacy audio analyzer verifier가 `live_detection_uses_filtered_wav=false`와 `filtered_wav_does_not_replace_live_pcm_detection=true`를 확인한다.

### 24. 해결됨 - Transform profile 변경으로 filtered WAV 재현성이 흔들리는 문제

- 위험: `Transform/audio_transform_profile.json`이 analyzer feedback으로 바뀌면 같은 raw WAV라도 filtered output이 달라질 수 있었다.
- 조치: `Transform/audio_voice_transform.py`가 각 transform manifest record에 `transform_profile_snapshot`을 기록하도록 했다.
- 구현 결과: manifest에는 profile path/source, profile mtime, SHA-256, 실제 적용 settings가 함께 남는다. `audio_transform_profile.json`에도 reproducibility contract가 기록된다.
- 실제 현재 값: `Transform/audio_transform_profile.json`은 `profile_changes_transform_output=true`, `manifest_snapshot_field=transform_profile_snapshot`을 기록한다.
- 검증: `Transform/verify_audio_voice_transform.py`와 `analyzer/verify_audio_analysis.py`가 profile snapshot과 reproducibility contract를 확인한다.

### 25. 해결됨 - `audio-transform-manifest.jsonl` append 이력에서 최신 항목 혼동 문제

- 위험: transform 반복 실행과 `--force` 실행으로 같은 source에 대한 여러 manifest record가 누적되어 최신 결과를 혼동할 수 있었다.
- 조치: `Transform/audio_voice_transform.py`에 `latest_manifest_records()`와 `latest_manifest_record_for()`를 추가했다.
- 구현 결과: 최신 transform record는 `source_path + filtered_path + profile_mtime_ns + profile_sha256` 기준으로 선택된다.
- 실제 현재 값: `data/audio-transform-manifest.jsonl` 기준 latest record 그룹은 19개이며, 확인한 최신 sample record는 `transform_profile_snapshot`을 포함한다.
- 검증: `Transform/verify_audio_voice_transform.py`가 같은 profile 반복 실행은 최신 1개로 보고, profile 변경 후에는 별도 최신 항목으로 분리되는 것을 확인한다.

### 26. 해결됨 - device index 기반 설정이 Windows 장치 변경에 취약하던 문제

- 위험: 카메라/마이크 index는 Windows 장치, 드라이버, privacy permission, 다른 앱 점유 상태에 따라 바뀔 수 있었다.
- 조치: `Camera/camera input/desktop_camera_app.py`에 `device_selection_contract()`와 `audio_device_selection_snapshot()`을 추가했다.
- 구현 결과: 카메라 index는 live validation 대상임을 contract로 남기고, 오디오 configured index는 filtered microphone candidate에 남아 있을 때만 사용한다. UI와 live-test는 선택된 microphone label, requested index, 선택 basis를 남긴다.
- 검증: `Camera/camera input/verify_profile_automation.py`가 device selection contract를 확인하고, live-test가 `audio_selection_basis=filtered_recordable_candidate`, `requested_audio_honored=None`을 출력했다.

### 27. 해결됨 - 외부 마이크 probe와 watchdog 비동기 흐름 재현이 어렵던 문제

- 위험: camera app은 background probe, reconnect watchdog, writer thread, analyzer thread를 동시에 사용한다.
- 조치: `audio_async_contract()`를 추가하고 verifier가 background probe, watchdog, bounded queue, live-test 필요 조건을 검사하도록 했다.
- 구현 결과: 외부 마이크 probe가 현재 stream을 유지한 채 동작한다는 계약, watchdog interval/stale callback 기준, callback non-blocking queue/drop-counter 기준이 코드에서 확인 가능해졌다.
- 검증: `PROFILE_AUTOMATION_VERIFICATION_PASSED status=ok records=509`에서 async contract와 queue contract를 확인했다.

### 28. 해결됨 - audio record queue가 꽉 차면 chunk drop을 놓칠 수 있던 문제

- 위험: callback을 막지 않기 위해 bounded queue를 사용하므로 writer가 밀리면 기록 청크가 손실될 수 있었다.
- 조치: live-test가 `audio_callback_chunks`, `audio_expected_chunks`, `audio_queue_limit`, `audio_queue_max_depth`, `audio_queue_remaining`, `audio_drain_complete`, `audio_overflows`를 출력하도록 했다.
- 구현 결과: queue drop 여부와 drain 완료 여부가 live-test 한 줄에서 확인된다. 앱 recording path도 stop summary에 `dropped_chunks`와 `queue_remaining`을 남긴다.
- 실제 현재 값: latest live-test는 `audio_callback_chunks=232`, `audio_expected_chunks=232`, `audio_queue_remaining=0`, `audio_drain_complete=true`, `audio_overflows=0`이었다.
- 검증: `cmd /c "CameraInterface.cmd live-test --duration 15 --analyze-after"`가 실제 장치에서 통과했다.

### 29. 해결됨 - writer thread 종료 timeout 때문에 끝부분 기록 누락 가능성이 보이지 않던 문제

- 위험: stop 시 writer thread join timeout이 있고, OS/file I/O 지연이 있으면 마지막 chunk flush가 늦을 수 있었다.
- 조치: `audio_recording_stop_summary()`를 추가해 stop 직후 WAV frames, expected frames, queue remaining, writer alive, flush complete 여부를 계산한다.
- 구현 결과: overlay/manual WAV 저장 후 `audio_recording_stop_summary_v1`에서 `flush_complete`, `writer_alive_after_join`, `expected_frames`, `wav_frames`를 확인할 수 있다. UI status도 flush complete/pending을 표시한다.
- 검증: `verify_profile_automation.py`의 streaming WAV fixture가 `flush_complete=true`, `queue_remaining=0`, `writer_alive_after_join=false`, `wav_frames >= expected_frames`를 확인한다.

### 30. 해결됨 - GUI text에 mojibake가 섞인 로그/문구 문제

- 위험: 일부 Korean UI/log text가 깨진 문자열로 기록되어 의미를 파악하기 어려웠다.
- 조치: 현재 실행 UI의 깨진 dependency/snapshot/frame 상태 문구를 영어 정상 문구로 교체했고, `Camera/camera input/README.md`와 `logs/2026-06-30.md`의 확인된 mojibake 문구를 정리했다.
- 구현 결과: `Camera/camera input` 현재 UI/README/log 범위에서 확인된 mojibake 패턴 검색 결과가 남지 않는다.
- 검증: UTF-8 readback 후 `rg`로 `Camera/camera input`과 `logs/2026-06-30.md`의 깨진 패턴을 검색했고 결과가 없었다.

### 31. 해결됨 - 로그 파일이 매우 길고 과거 구조 설명이 함께 남아 있던 문제

- 위험: `logs/2026-06-29.md`, `logs/2026-06-30.md`에는 이전 구조, 이동 전 경로, 현재 구조가 모두 섞여 있었다.
- 조치: `logs/CURRENT_STATE.md`를 추가하고 `logs.md`의 첫 항목으로 연결했다.
- 구현 결과: 현재 active 구조, read order, Git fallback 검증 기준을 먼저 확인한 뒤 dated log를 historical note로 읽도록 기준을 고정했다.
- 검증: `analyzer/verify_workspace_contracts.py`가 `logs.md`에 `CURRENT_STATE.md` 링크가 있고 current state 문서에 `data/testData/liveTests`와 `git status` fallback 기준이 있는지 확인한다.

### 32. 해결됨 - `.git` 폴더가 있지만 현재 checkout에서 `git status`가 실패하던 문제

- 위험: 표면적으로 `.git` 디렉터리가 있어도 현재 폴더는 정상 git repository로 인식되지 않았다.
- 조치: `.git` 내부를 수정하지 않고 `workspace_git_status_contract_v1` 검증을 추가했다.
- 구현 결과: 현재 checkout에서는 `git_status_works=false`, `fallback_required=true`, fallback은 `file_readback_and_verifier_commands`로 명시된다.
- 검증: `analyzer/verify_workspace_contracts.py`가 실제 `git status --short` 실패를 확인하고 file-based verifier fallback 계약을 통과시킨다.

### 33. 해결됨 - `.gitignore`가 없어 runtime artifact가 섞일 수 있던 문제

- 위험: 큰 WAV, ONNX, task, JSONL runtime artifact가 저장소/백업 대상에 섞일 수 있었다.
- 조치: root `.gitignore`를 추가했다.
- 구현 결과: `data/camera-audio-pairs.jsonl`, transform manifest, pair archive, raw/filtered WAV, runtime task, training JSONL, testData, ONNX, SampleData task, Python cache를 ignore 대상으로 고정했다. README와 local policy 문서는 예외로 남긴다.
- 검증: `verify_workspace_contracts.py`가 required ignore pattern set을 직접 검사한다.

### 34. 해결됨 - local-only 오디오/카메라 evidence가 workspace 안에 저장되는 문제

- 위험: 실제 WAV, motion/audio JSONL에는 사용자의 환경/음성/카메라 움직임 정보가 들어갈 수 있었다.
- 조치: `data/LOCAL_ONLY.md`를 추가하고 `data/README.md`에 공유/백업 전 확인 기준을 연결했다.
- 구현 결과: runtime JSONL, WAV, `.task`, training, archive, testData artifacts를 local-only evidence로 문서화했고, 외부 공유 전 검토 대상을 명확히 했다.
- 검증: `verify_workspace_contracts.py`가 local-only 문서에 주요 runtime path와 `before sharing` 기준이 있는지 확인한다.

### 35. 해결됨 - live-test 산출물이 실제 데이터 폴더에 남던 문제

- 위험: 테스트용 live WAV와 JSONL이 실제 학습/분석 source와 같은 위치에 남아 production profile 학습에 섞일 수 있었다.
- 조치: `Camera/camera input/verify_live_camera_audio.py`의 기본 output을 `data/testData/liveTests`로 분리했다. production 경로를 쓰려면 `--production-data`를 명시해야 한다.
- 구현 결과: bounded live-test raw WAV, filtered WAV, pair JSONL, analyzer output, runtime task package가 모두 `data/testData/liveTests` 아래에 생성된다. realtime pipeline source snapshot도 명시된 raw path와 pair path만 사용하도록 수정했다.
- 실제 현재 값: latest live-test는 `artifact_scope=bounded_test`, WAV `data/testData/liveTests/rowData/live-camera-audio-test-20260630-210613.wav`, pair JSONL `data/testData/liveTests/camera-audio-pairs.jsonl`, analyzer `sync_pairs=110`, `training_pairs=110`으로 통과했다. production `data/camera-audio-pairs.jsonl` 크기는 1579378바이트로 유지됐다.
- 검증: `live-test --duration 15 --analyze-after`, `verify_workspace_contracts.py`, `verify_realtime_pipeline.py`가 testData 분리와 production path 미혼입을 확인했다.

### 36. 해결됨 - analyzer verifier가 real data를 덮어쓴 전력 재발 위험

- 위험: 새 verifier를 만들 때 temp path를 쓰지 않으면 실제 `data/camera-audio-pairs.jsonl` 같은 evidence를 손상할 수 있었다.
- 조치: `analyzer/verify_workspace_contracts.py`에 high-risk verifier isolation contract를 추가했다.
- 구현 결과: realtime/training/camera-audio/transform/profile/Mike/audio-detector verifier가 `TemporaryDirectory`, temp paired path, temp raw path, old path restore marker 같은 격리 표식을 갖는지 정적으로 확인한다. live-test도 기본 `data/testData/liveTests` scope와 `--production-data` opt-in을 검사한다.
- 검증: `WORKSPACE_CONTRACT_VERIFICATION_PASSED git=fallback local_only=ok live_test=testData`가 verifier isolation 항목까지 통과했다.

### 37. 해결됨 - `CameraInterface.cmd install-gpu`가 OpenCV uninstall/install을 즉시 실행하던 문제

- 위험: GPU 설치 흐름이 OpenCV package를 uninstall한 뒤 wheel을 설치해 Python 환경을 바꿀 수 있었다.
- 조치: advanced CUDA OpenCV uninstall 단계 앞에 `CAMERA_INTERFACE_ALLOW_OPENCV_UNINSTALL=1` opt-in guard를 추가했다.
- 구현 결과: 명시 opt-in이 없으면 OpenCV uninstall을 거부하고 CPU fallback 검증 경로로 돌아간다. opt-in이 있을 때도 uninstall 전 `pip freeze`와 Python runtime 정보를 출력한다.
- 검증: `analyzer/verify_launcher_contracts.py`가 uninstall 명령보다 앞에 guard가 있고 `pip freeze`가 uninstall 전에 있는지 확인한다.

### 38. 해결됨 - launcher가 선택하는 Python을 검증 결과에 남기지 않던 문제

- 위험: launcher는 localappdata Python, `where python`, `where py` 순서로 실행 파일을 찾으므로 실행 시점 Python이 바뀔 수 있었다.
- 조치: `CameraInterface.cmd python-info` 명령을 추가했다.
- 구현 결과: launcher가 실제 선택한 `sys.executable`과 Python version을 `CAMERA_INTERFACE_PYTHON_INFO` 한 줄로 출력한다.
- 실제 현재 값: `C:\Users\abc20\AppData\Local\Python\pythoncore-3.11-64\python.exe`, Python `3.11.9`.
- 검증: `cmd /c "CameraInterface.cmd python-info"`와 `verify_launcher_contracts.py`가 통과했다.

### 39. 해결됨 - root launcher 기본 실행이 background `start`라 자동화 검증에 부적합하던 문제

- 위험: 기본 실행은 새 창으로 app을 띄우고 바로 종료하므로 자동화에서 app 실패를 exit code로 알기 어려웠다.
- 조치: `CameraInterface.cmd run-foreground` 명령을 추가하고, `doctor`에 launcher/workspace contract verifier를 포함했다.
- 구현 결과: 일반 사용은 기존 background 실행을 유지하되, 검증 목적이면 `run-foreground`, `doctor`, `live-test`, 직접 Python verifier처럼 exit code가 확인되는 경로를 사용할 수 있다.
- 검증: `verify_launcher_contracts.py`가 foreground command와 doctor contract verifier 포함을 확인한다.

### 40. 해결됨 - 문서와 코드의 경로 이름이 빠르게 바뀐 흔적 때문에 active path를 혼동하던 문제

- 위험: `Audio/audio data`, `Camera/track data`, `Camera/Audio/...`, root `data` 등 여러 세대의 경로 표현이 남아 새 작업자가 잘못된 path를 고를 수 있었다.
- 조치: `data/ACTIVE_PATHS.md`를 추가하고 `logs/CURRENT_STATE.md`, `data/README.md`, `Camera/camera input/README.md`에서 최신 path contract를 연결했다.
- 구현 결과: active runtime evidence, archives, rowData, filteringData, runtimeTasks, trainingData, testData 경로와 historical names를 분리했다. dated log보다 `ACTIVE_PATHS.md`, `data/README.md`, code constants를 우선한다는 기준이 생겼다.
- 검증: `verify_launcher_contracts.py`와 `verify_workspace_contracts.py`가 active path 문서와 historical-name warning을 확인한다.

### 41. 해결됨 - profile/model/task artifact 사이 우선순위가 복잡하던 문제

- 위험: runtime detector가 `.task`, JSON weight, profile recommendation, built-in baseline을 순서대로 사용할 수 있어 실제 판단 source가 불명확할 수 있었다.
- 조치: motion/audio vector에 `runtime_artifact_contract`를 추가하고, training manifest와 runtime `.task` package에 `runtime_artifact_priority`를 기록했다.
- 구현 결과: detector vector와 training 산출물이 `data/runtimeTasks/camera-audio-detector-latest.task` 우선, detector JSON weight fallback, profile recommendation, built-in baseline 순서를 직접 가진다.
- 실제 현재 값: live-test 최신 track/audio vector 모두 `selected_source=runtime_task_package`로 기록됐다.
- 검증: `verify_motion_core.py`, `verify_audio_detector.py`, `verify_training_pipeline.py`, live-test JSONL readback이 runtime artifact priority와 selected source를 확인했다.

### 42. 해결됨 - learned model 이름이 완전 학습 모델처럼 보이던 문제

- 위험: `motion_model_weights.json`, `audio_model_weights.json`, `sync_model_weights.json`가 neural network나 강한 classifier처럼 오해될 수 있었다.
- 조치: motion/audio vector, training manifest, JSON weight files, runtime `.task` package에 `model_interpretation_contract` 또는 `interpretation_contract`를 추가했다.
- 구현 결과: learned artifact는 `bounded_confidence_adjustment`, `stdlib_json_logistic_weights`, `not_neural_network=true`로 고정됐다. motion은 shape baseline, audio는 RMS/peak/ZCR baseline을 유지한다.
- 실제 현재 값: 실제 `training_manifest.json`, motion/audio/sync weight JSON, latest runtime `.task` readback에서 `role=bounded_confidence_adjustment`, `not_neural_network=true`를 확인했다.
- 검증: `training_pipeline.py` 실행으로 실제 산출물을 재생성했고, `verify_training_pipeline.py`와 산출물 readback이 계약을 확인했다.

### 43. 해결됨 - v1 person/non-person gate의 환경 의존성이 숨겨지던 문제

- 위험: shape 기반 person/non-person gate가 조명, 카메라 각도, 배경 움직임에 따라 흔들릴 수 있는데 일반 person detector처럼 보일 수 있었다.
- 조치: `primary_label.environment_dependent_shape_gate=true`와 `person_classification.interpretation_contract`를 motion vector에 추가했다.
- 구현 결과: 각 track vector가 `basis=shape_features_from_motion_region`, `environment_dependent=true`, `requires_environment_validation=true`, `not_detector_backed_final_label=true`를 저장한다.
- 검증: `verify_motion_core.py`와 live-test 최신 track vector readback이 shape gate 환경 의존 계약을 확인했다.

### 44. 해결됨 - face micro-change가 subtle-expression 판단처럼 보이던 문제

- 위험: `v3_face_micro_changes`를 표정, 감정, 시선, 미세표정 판단으로 과해석할 수 있었다.
- 조치: `v3_face_micro_changes.interpretation_contract`를 추가했다.
- 구현 결과: face micro-change는 `measurement=bounded_roi_frame_diff`이며 `not_expression_recognition`, `not_subtle_expression_judgment`, `not_emotion_analysis`, `not_gaze_tracking`이 모두 true로 기록된다.
- 실제 현재 값: live-test의 face micro vector readback에서 `bounded_roi_frame_diff`, expression/emotion/gaze 아님을 확인했다.
- 검증: `verify_motion_core.py`와 live-test JSONL readback이 face micro-change 해석 계약을 확인했다.

### 45. 해결됨 - audio tone label이 의미/감정 분석처럼 보이던 문제

- 위험: `tone` label이 STT, 언어 이해, 감정 분석, 화자 식별처럼 오해될 수 있었다.
- 조치: audio vector의 `secondary_labels.tone.interpretation_contract`와 `model_interpretation_contract`를 추가했다.
- 구현 결과: tone label은 `basis=rms_peak_zcr_signal_proxy`이며 `not_stt`, `not_semantic_analysis`, `not_emotion_analysis`, `not_speaker_identity`, `not_language_understanding`가 true로 기록된다.
- 실제 현재 값: live-test 최신 audio vector readback에서 tone proxy 계약을 확인했다.
- 검증: `verify_audio_detector.py`와 live-test JSONL readback이 audio tone 해석 계약을 확인했다.

### 46. 해결됨 - Windows live device 검증이 과거 성공 로그로 과신되던 문제

- 위험: 장치 index, privacy permission, 드라이버 상태가 바뀌면 이전 live-test 성공이 현재 상태를 보장하지 못했다.
- 조치: bounded live-test가 `data/testData/liveTests/last-live-test-result.json`에 current-run health contract를 저장하도록 했다.
- 구현 결과: health JSON은 `current_run_only=true`, `requires_rerun_for_current_device_claim=true`, camera backend, audio device selection, queue drain, overflow, analyzer status를 기록한다.
- 실제 현재 값: 최신 live-test는 `camera_index=0`, `backend=MSMF`, `audio_device=2`, `audio_drain_complete=true`, `audio_overflows=0`, `analyzer=ok`로 통과했다.
- 검증: live-test 실행과 health JSON readback으로 current-run evidence 계약을 확인했다.

### 47. 해결됨 - verifier 통과와 GUI 장시간 체감이 섞이던 문제

- 위험: synthetic verifier와 짧은 bounded live-test를 장시간 GUI 체감 검증으로 오해할 수 있었다.
- 조치: live-test health JSON에 `gui_runtime_contract`를 추가하고, camera README에 `run-foreground` 또는 직접 관찰이 필요한 범위를 명시했다.
- 구현 결과: bounded live-test는 device IO와 queue drain 증거이고, long-running GUI feel은 별도 `run-foreground`/관찰이 필요하다는 계약이 저장된다.
- 검증: `last-live-test-result.json`에서 `does_not_prove_long_running_gui_feel=true`, `long_running_gui_requires_run_foreground_or_user_observation=true`를 확인했다.

### 48. 해결됨 - long-running session disk growth 정책이 부족하던 문제

- 위험: WAV, filtered WAV, JSONL, transform manifest, runtime task package가 계속 쌓여도 확인 기준이 없었다.
- 조치: `analyzer/storage_policy.py`, `analyzer/verify_storage_policy.py`, `CameraInterface.cmd storage-report`를 추가했다.
- 구현 결과: 자동 삭제는 꺼져 있고(`automatic_delete_enabled=false`), 기본 정책은 local evidence 보존이며, pair JSONL rotation과 수동 정리 전 `data/LOCAL_ONLY.md` 확인을 계약화했다.
- 실제 현재 값: storage report는 `total_tracked_bytes=68717581`, `production_test_wavs=10`, `production_test_filtered_wavs=10`, `default_action=preserve_local_evidence`를 출력했다.
- 검증: `verify_storage_policy.py`, `CameraInterface.cmd doctor`, `storage_policy.py` 직접 실행이 통과했다.

### 49. 해결됨 - runtime과 test WAV artifact 이름이 production namespace에 섞이던 문제

- 위험: 과거 `data/rowData/live-camera-audio-test-*.wav`와 `data/filteringData/live-camera-audio-test-*-filtered.wav`가 production glob에 섞일 수 있었다.
- 조치: production realtime source snapshot, Transform 기본 source scan, audio filtered WAV analyzer scan에서 `live-camera-audio-test-*` prefix를 제외했다. testData 명시 경로는 그대로 처리한다.
- 구현 결과: snapshot/transform/profile summary가 `ignored_test_wav_count`와 ignored path를 남긴다.
- 실제 현재 값: production realtime snapshot은 raw test WAV 10개를 제외했고 `snapshot_has_live_test=false`였다. audio profile은 filtered test WAV 10개를 제외하고 production filtered WAV 1개만 읽었다.
- 검증: `verify_realtime_pipeline.py`, `verify_audio_voice_transform.py`, `verify_audio_analysis.py`, actual realtime forced run과 profile/state readback이 통과했다.

### 50. 해결됨 - 구조가 문서보다 코드 상수에 더 강하게 묶이던 문제

- 위험: README만 맞고 실제 code constants가 다른 경로를 계속 사용하면 구조 문서가 무력해질 수 있었다.
- 조치: `verify_workspace_contracts.py`가 active path docs뿐 아니라 `run_realtime_pipeline.py`, `training_pipeline.py`, `paired_data_io.py`, `audio_voice_transform.py`, `storage_policy.py`, camera/Mike/live-test path constants를 직접 검증하게 했다.
- 구현 결과: active path 문서, production code constants, storage policy, live-test/testData 분리, production test WAV 제외 규칙이 한 verifier에 묶였다.
- 검증: `WORKSPACE_CONTRACT_VERIFICATION_PASSED git=fallback local_only=ok live_test=testData storage=ok paths=ok`와 `LAUNCHER_CONTRACT_VERIFICATION_PASSED ... storage=ok`가 통과했다.

## 남은 위험 요소

현재 기록된 1~50번 위험 요소는 코드/문서/verifier/live-test 기준으로 해결됐다.

## 요구사항 검증

- 요구사항: 46번부터 50번까지 5개 문제를 해결한다.
- 확인 결과: 1~50번을 `해결된 부분`으로 묶었다. 현재 이 파일에 기록된 위험 요소는 실제 코드/문서/verifier/live-test 기준으로 해결했다.
- 작업 범위:
  - live-test current-run health JSON 추가.
  - bounded live-test와 long-running GUI 체감 검증 범위 분리.
  - storage policy/report와 doctor storage verifier 추가.
  - production raw/filtered WAV scan에서 old live-test prefix 제외.
  - active path docs와 production code constants 검증 강화.

## 정방향 검증

- 정상 사용 흐름 기준 확인:
  - 카메라/마이크 입력은 active `data/camera-audio-pairs.jsonl`에 append한다.
  - active pair JSONL은 크기 제한을 넘으면 `data/pairArchives`로 회전된다.
  - Transform은 `data/rowData/*.wav`를 읽고 `data/filteringData`를 만든다.
  - analyzer/training은 normalized pair output을 `data/trainingData`에 쓴다.
  - runtime detector `.task`는 `data/runtimeTasks`에 쓴다.
  - legacy analyzer 경로는 root analyzer 구현만 위임한다.
  - camera overlay audio와 standalone Mike Inputer는 서로 다른 capture contract를 가진다.
  - analyzer/training 산출물은 overlay observation과 confirmed speech를 분리한다.
  - sync pair/training eligibility는 monotonic timestamp와 session id를 요구한다.
  - camera app과 live-test는 local modules를 `sys.path.insert()` 없이 파일 경로로 로드한다.
  - dependency readiness report는 missing dependency를 reduced 기능으로 표시한다.
  - motion vector의 `primary_label`은 default label이 detector-backed final label이 아님을 표시한다.
  - motion profile은 face precision과 actual face detection 비율을 별도로 보여준다.
  - MediaPipe sample model은 dependency/settings/latency 확인 없이는 active runtime으로 표시되지 않는다.
  - audio detector live path는 filtered WAV가 아니라 raw PCM chunk임을 vector/profile에 남긴다.
  - Transform manifest는 adaptive profile snapshot과 최신 항목 선택 기준을 남긴다.
  - camera app은 device selection, async audio, recording queue contract를 노출한다.
  - live-test는 audio queue가 drop 없이 drain 되었는지 한 줄 결과에 표시한다.
  - recording stop summary는 WAV frame count와 expected frame count를 비교해 flush 완료 여부를 표시한다.
  - 로그 판단은 `logs/CURRENT_STATE.md`를 먼저 보고 dated log를 historical note로 본다.
  - Git이 동작하지 않는 checkout에서는 verifier와 UTF-8 file readback을 변경 확인 기준으로 삼는다.
  - live-test는 기본적으로 production `data/rowData`가 아니라 `data/testData/liveTests/rowData`에 쓴다.
  - high-risk verifier는 temp/testData 경로를 사용한다는 격리 표식을 workspace verifier가 검사한다.
  - GPU OpenCV uninstall은 `CAMERA_INTERFACE_ALLOW_OPENCV_UNINSTALL=1` 없이는 실행되지 않는다.
  - launcher Python runtime은 `CameraInterface.cmd python-info`로 직접 확인한다.
  - 자동화 검증에는 `run-foreground`, `doctor`, `live-test`, 직접 Python verifier를 사용한다.
  - active path 판단은 `data/ACTIVE_PATHS.md`와 code constants를 우선한다.
  - motion/audio detector vector는 runtime `.task` 우선, JSON weight fallback, profile recommendation, built-in baseline 순서를 `runtime_artifact_contract`에 남긴다.
  - training manifest와 runtime `.task` package는 같은 우선순위를 `runtime_artifact_priority`에 남긴다.
  - motion/audio/sync learned weight artifact는 `bounded_confidence_adjustment`와 `not_neural_network=true`를 기록한다.
  - v1 person/non-person gate는 환경 의존 shape evidence이며 final detector label이 아님을 vector에 남긴다.
  - face micro-change는 expression/emotion/gaze가 아니라 bounded ROI frame diff evidence임을 vector에 남긴다.
  - audio tone은 STT/content/emotion/speaker identity가 아니라 RMS/peak/ZCR signal proxy임을 vector에 남긴다.
  - live-test는 `last-live-test-result.json`에 current-run device/queue/analyzer health를 남긴다.
  - bounded live-test는 device IO 증거이며, 장시간 GUI 체감은 `run-foreground` 또는 직접 관찰이 필요하다고 health contract에 남긴다.
  - `storage-report`는 local evidence 사용량을 보고하되 자동 삭제하지 않는다.
  - production realtime/transform/audio analysis는 `data/rowData`와 `data/filteringData`의 old `live-camera-audio-test-*` 파일을 기본 source에서 제외한다.
  - workspace verifier는 active path 문서와 production code constants를 직접 비교한다.

## 역방향 검증

- 코드가 틀렸다고 가정하고 본 확인:
  - verifier 실행 후에도 real profile/manifest에 `AppData\Local\Temp`가 남지 않는지 검색했다.
  - `data/rowData`에 `.task`가 남아 있지 않은지 확인했다.
  - `data/runtimeTasks`에 latest runtime task가 생성되는지 확인했다.
  - `data/trainingData/camera-audio-training-pairs.jsonl`이 training output으로 생성되는지 확인했다.
  - active pair JSONL과 archive pair JSONL이 분리되어 있는지 확인했다.
  - wrapper verifier가 root analyzer delegated symbol을 확인했다.
  - camera/Mike verifier가 각 capture contract를 확인했다.
  - training verifier가 timestamp/session 누락 record를 invalid로 세는지 확인했다.
  - training/realtime verifier가 `DEFAULT_PAIRED_DATA_PATH` 중복 선언 재발을 막는지 확인했다.
  - profile automation verifier가 대상 파일에 `sys.path.insert`가 남아 있지 않은지 확인했다.
  - GPU verifier가 GPU provider 준비 상태와 별개로 default runtime GPU 사용 여부를 표시하는지 확인했다.
  - motion analyzer verifier가 `face_precision`과 `mediapipe_face_landmarker` contract를 확인했다.
  - audio verifier가 live PCM path와 filtered WAV review path가 분리되어 있는지 확인했다.
  - transform verifier가 `transform_profile_snapshot`과 최신 manifest selector를 확인했다.
  - profile automation verifier가 device selection, async audio, queue/flush contract를 확인했다.
  - live-test가 `audio_drain_complete=true`, `audio_queue_remaining=0`, `audio_overflows=0`을 출력하는지 확인했다.
  - 현재 UI/README/log 대상 mojibake 검색 결과가 없는지 확인했다.
  - workspace contract verifier가 `.gitignore`, local-only policy, current state log, Git fallback을 확인했다.
  - realtime pipeline verifier가 명시된 raw/test path source snapshot을 확인했다.
  - bounded live-test가 production pair file이 아니라 `data/testData/liveTests/camera-audio-pairs.jsonl`에 기록되는지 확인했다.
  - workspace contract verifier가 high-risk verifier isolation markers를 확인했다.
  - launcher contract verifier가 `python-info`, `run-foreground`, `install-gpu` guard, doctor verifier inclusion, active path docs를 확인했다.
  - `CameraInterface.cmd python-info`가 실제 launcher 선택 Python executable/version을 출력했다.
  - detector vector readback에서 과거 누적 live-test record가 먼저 잡힐 수 있음을 확인하고, 최신 record 기준으로 계약 필드를 다시 스캔했다.
  - 실제 `training_manifest.json`, motion/audio/sync weight JSON, latest runtime `.task`에 learned model 해석 계약이 들어갔는지 readback했다.
  - live-test 최신 track vector에서 `runtime_artifact_contract.selected_source=runtime_task_package`, `model_interpretation_contract.role=bounded_confidence_adjustment`, `environment_dependent=true`를 확인했다.
  - live-test face micro vector에서 `bounded_roi_frame_diff`와 expression/emotion/gaze 아님을 확인했다.
  - live-test audio vector에서 `runtime_task_package`, `bounded_confidence_adjustment`, `rms_peak_zcr_signal_proxy`를 확인했다.
  - live-test health JSON readback에서 `current_run_only=true`, `requires_rerun_for_current_device_claim=true`, `audio.drain_complete=true`, `audio.overflows=0`을 확인했다.
  - production realtime snapshot readback에서 raw test WAV 10개가 ignored 처리되고 fingerprints에는 live-test 파일이 없는 것을 확인했다.
  - production audio profile readback에서 filtered test WAV 10개가 ignored 처리되고 production filtered WAV 1개만 읽힌 것을 확인했다.
  - storage report에서 automatic delete가 false이고 tracked local evidence size가 출력되는 것을 확인했다.

## 테스트

- 실행한 확인:
  - `python -m py_compile` 대상:
    - `analyzer/paired_data_io.py`
    - `analyzer/run_realtime_pipeline.py`
    - `analyzer/training_pipeline.py`
    - `analyzer/audio_analysis.py`
    - `analyzer/analyze_camera_audio.py`
    - `analyzer/verify_realtime_pipeline.py`
    - `analyzer/verify_training_pipeline.py`
    - `analyzer/verify_audio_analysis.py`
    - `analyzer/verify_camera_audio_analyzer.py`
    - `Camera/motion detector/motion_tracker_feature.py`
    - `Audio/audio detector/audio_detector_feature.py`
    - `Camera/motion analyzer/analyze_track_data.py`
    - `Audio/audio analyzer/analyze_audio_data.py`
    - `Camera/motion analyzer/verify_motion_analyzer.py`
    - `Audio/audio analyzer/verify_audio_analyzer.py`
    - `Camera/camera input/desktop_camera_app.py`
    - `Camera/camera input/verify_live_camera_audio.py`
    - `Camera/camera input/verify_profile_automation.py`
    - `Camera/motion detector/gpu_assist.py`
    - `Camera/motion detector/verify_gpu_assist.py`
    - `Audio/Mike inputer/desktop_mike_app.py`
    - `Audio/Mike inputer/verify_mike_inputer.py`
  - `python Camera/motion analyzer/verify_motion_analyzer.py`
    - `MOTION_ANALYZER_VERIFICATION_PASSED schema=track_vector_v3 person_records=4 non_person_records=3 learning=coverage sync=monotonic_ns`
  - `python Audio/audio analyzer/verify_audio_analyzer.py`
    - `AUDIO_ANALYZER_VERIFICATION_PASSED records=2`
  - `python analyzer/verify_audio_analysis.py`
    - `ROOT_AUDIO_ANALYSIS_VERIFICATION_PASSED records=2 overlay_observations=1 filtered_wavs=1 transform_profile=ok`
  - `python analyzer/verify_training_pipeline.py`
    - `CAMERA_AUDIO_TRAINING_PIPELINE_VERIFICATION_PASSED pairs=8 models=motion+audio+sync task=runtimeTasks`
  - `python analyzer/verify_realtime_pipeline.py`
    - `CAMERA_AUDIO_REALTIME_PIPELINE_VERIFICATION_PASSED force=ok skip=ok changed=ok transform=ok`
  - `python analyzer/verify_camera_audio_analyzer.py`
    - `CAMERA_AUDIO_ANALYZER_VERIFICATION_PASSED sync_pairs=3 sync_rate=1.0 profiles=motion+audio`
  - `python analyzer/verify_motion_analysis.py`
    - `ROOT_MOTION_ANALYSIS_VERIFICATION_PASSED schema=track_vector_v3 person_records=4 non_person_records=3 learning=coverage sync=monotonic_ns`
  - `python Camera/motion analyzer/verify_motion_analyzer.py`
    - `MOTION_ANALYZER_VERIFICATION_PASSED schema=track_vector_v3 person_records=4 non_person_records=3 learning=coverage sync=monotonic_ns`
  - `python analyzer/verify_audio_analysis.py`
    - `ROOT_AUDIO_ANALYSIS_VERIFICATION_PASSED records=2 overlay_observations=1 filtered_wavs=1 transform_profile=ok`
  - `python Audio/audio analyzer/verify_audio_analyzer.py`
    - `AUDIO_ANALYZER_VERIFICATION_PASSED records=2`
  - `python Transform/verify_audio_voice_transform.py`
    - `AUDIO_VOICE_TRANSFORM_VERIFICATION_PASSED raw=rowData filtered=filteringData profile=adaptive wav=pcm16`
  - `python Camera/motion detector/verify_motion_core.py`
    - `PY_MOTION_CORE_VERIFICATION_PASSED schema=track_vector_v3 ...`
  - `python Camera/motion detector/verify_gpu_assist.py`
    - `GPU_ASSIST_STATUS ... "default_runtime_contract_verified": true ... "default_runtime_enabled": false ... "requires_explicit_enable": true`
  - `python Audio/audio detector/verify_audio_detector.py`
    - `AUDIO_DETECTOR_VERIFICATION_PASSED speech=True pair_lines=audio_data`
  - `python Camera/camera input/verify_profile_automation.py`
    - `PROFILE_AUTOMATION_VERIFICATION_PASSED status=ok records=509`
  - dependency readiness report 직접 확인:
    - `schema=camera_interface_dependency_readiness_v1`
    - `status=ready`
    - `camera.opencv_available=true`
    - `motion.dependencies_ready=true`
    - `audio.sounddevice_available=true`
    - `audio.detector_dependencies_ready=true`
    - `gpu.default_gpu_assist_enabled=false`
    - `gpu.default_v2_2_onnx_enabled=false`
  - `cmd /c "CameraInterface.cmd live-test --duration 15 --analyze-after"`
    - `LIVE_CAMERA_AUDIO_TEST_RESULT status=ok duration=15.45s camera_index=0 backend=MSMF audio_device=2 audio_devices=4 frames=450 motion_vectors=0 person_tracks=0 micro_face_vectors=0 audio_chunks=233 audio_vectors=233 speech_chunks=2 audio_peak=2.6886% audio_rms=0.7748% audio_overflows=0 analyzer=ok`
    - 생성 WAV: `data/rowData/live-camera-audio-test-20260630-200930.wav`
    - 앞으로 남은 위험 요소를 고칠 때는 장치 접근이 가능한 한 live camera/audio test도 매번 검증에 포함한다.
  - `cmd /c "CameraInterface.cmd live-test --duration 15 --analyze-after"` 재실행:
    - `LIVE_CAMERA_AUDIO_TEST_RESULT status=ok duration=15.41s camera_index=0 backend=MSMF audio_device=2 audio_devices=4 frames=447 motion_vectors=0 person_tracks=0 micro_face_vectors=0 audio_chunks=232 audio_vectors=232 speech_chunks=0 audio_peak=0.5280% audio_rms=0.1706% audio_overflows=0 analyzer=ok`
    - 생성 WAV: `data/rowData/live-camera-audio-test-20260630-202647.wav`
  - `cmd /c "CameraInterface.cmd live-test --duration 15 --analyze-after"` 재실행:
    - `LIVE_CAMERA_AUDIO_TEST_RESULT status=ok duration=15.36s camera_index=0 backend=MSMF audio_device=2 audio_devices=4 frames=447 motion_vectors=0 person_tracks=0 micro_face_vectors=0 audio_chunks=232 audio_vectors=232 speech_chunks=1 audio_peak=4.1016% audio_rms=0.3729% audio_overflows=0 analyzer=ok`
    - 생성 WAV: `data/rowData/live-camera-audio-test-20260630-204051.wav`
  - `cmd /c "CameraInterface.cmd live-test --duration 15 --analyze-after"` 재실행:
    - `LIVE_CAMERA_AUDIO_TEST_RESULT status=ok duration=15.52s camera_index=0 backend=MSMF audio_device=2 audio_devices=4 audio_selection_basis=filtered_recordable_candidate requested_audio_device=None requested_audio_honored=None frames=447 motion_vectors=1 person_tracks=0 micro_face_vectors=0 audio_chunks=232 audio_vectors=232 speech_chunks=0 audio_peak=1.2299% audio_rms=0.3301% audio_callback_chunks=232 audio_expected_chunks=232 audio_queue_limit=256 audio_queue_max_depth=2 audio_queue_remaining=0 audio_drain_complete=true audio_overflows=0 analyzer=ok`
    - 생성 WAV: `data/rowData/live-camera-audio-test-20260630-205223.wav`
  - `cmd /c "CameraInterface.cmd live-test --duration 15 --analyze-after"` 재실행:
    - `LIVE_CAMERA_AUDIO_TEST_RESULT status=ok artifact_scope=bounded_test duration=15.47s camera_index=0 backend=MSMF audio_device=2 audio_devices=4 audio_selection_basis=filtered_recordable_candidate requested_audio_device=None requested_audio_honored=None frames=441 motion_vectors=110 person_tracks=17 micro_face_vectors=17 audio_chunks=233 audio_vectors=233 speech_chunks=0 audio_peak=0.4578% audio_rms=0.1369% audio_callback_chunks=233 audio_expected_chunks=233 audio_queue_limit=256 audio_queue_max_depth=5 audio_queue_remaining=0 audio_drain_complete=true audio_overflows=0 analyzer=ok`
    - 생성 WAV: `data/testData/liveTests/rowData/live-camera-audio-test-20260630-210613.wav`
    - test pair JSONL: `data/testData/liveTests/camera-audio-pairs.jsonl`
    - test analyzer: `sync_pairs=110`, `training_pairs=110`
  - `cmd /c "CameraInterface.cmd live-test --duration 15 --analyze-after"` 재실행:
    - `LIVE_CAMERA_AUDIO_TEST_RESULT status=ok artifact_scope=bounded_test duration=15.45s camera_index=0 backend=MSMF audio_device=2 audio_devices=4 audio_selection_basis=filtered_recordable_candidate requested_audio_device=None requested_audio_honored=None frames=444 motion_vectors=478 person_tracks=221 micro_face_vectors=221 audio_chunks=232 audio_vectors=232 speech_chunks=6 audio_peak=4.3213% audio_rms=1.1706% audio_callback_chunks=232 audio_expected_chunks=232 audio_queue_limit=256 audio_queue_max_depth=5 audio_queue_remaining=0 audio_drain_complete=true audio_overflows=0 analyzer=ok`
    - 생성 WAV: `data/testData/liveTests/rowData/live-camera-audio-test-20260630-211218.wav`
    - test pair JSONL: `data/testData/liveTests/camera-audio-pairs.jsonl`
    - test analyzer: `sync_pairs=465`, `training_pairs=588`
  - `python Audio/Mike inputer/verify_mike_inputer.py`
    - `MIKE_INPUTER_VERIFICATION_PASSED devices=2 wav_frames=160 detector=ok`
  - `python analyzer/verify_workspace_contracts.py`
    - `WORKSPACE_CONTRACT_VERIFICATION_PASSED git=fallback local_only=ok live_test=testData`
  - `python analyzer/verify_launcher_contracts.py`
    - `LAUNCHER_CONTRACT_VERIFICATION_PASSED python_info=ok foreground=ok gpu_guard=ok active_paths=ok`
  - `cmd /c "CameraInterface.cmd python-info"`
    - `CAMERA_INTERFACE_PYTHON_INFO executable=C:\Users\abc20\AppData\Local\Python\pythoncore-3.11-64\python.exe version=3.11.9 ...`
  - `cmd /c "CameraInterface.cmd doctor"`
    - `WORKSPACE_CONTRACT_VERIFICATION_PASSED git=fallback local_only=ok live_test=testData`
    - `LAUNCHER_CONTRACT_VERIFICATION_PASSED python_info=ok foreground=ok gpu_guard=ok active_paths=ok`
    - `PROFILE_AUTOMATION_VERIFICATION_PASSED status=ok records=509`
    - `PY_MOTION_CORE_VERIFICATION_PASSED schema=track_vector_v3 ...`
    - `ROOT_MOTION_ANALYSIS_VERIFICATION_PASSED schema=track_vector_v3 ...`
    - `ROOT_AUDIO_ANALYSIS_VERIFICATION_PASSED records=2 overlay_observations=1 filtered_wavs=1 transform_profile=ok`
    - `CAMERA_AUDIO_ANALYZER_VERIFICATION_PASSED sync_pairs=3 sync_rate=1.0 profiles=motion+audio`
    - `AUDIO_VOICE_TRANSFORM_VERIFICATION_PASSED raw=rowData filtered=filteringData profile=adaptive wav=pcm16`
    - `CAMERA_AUDIO_REALTIME_PIPELINE_VERIFICATION_PASSED force=ok skip=ok changed=ok transform=ok`
    - `CAMERA_AUDIO_TRAINING_PIPELINE_VERIFICATION_PASSED pairs=8 models=motion+audio+sync task=runtimeTasks`
    - `MIKE_INPUTER_VERIFICATION_PASSED devices=2 wav_frames=160 detector=ok`
    - `AUDIO_DETECTOR_VERIFICATION_PASSED speech=True pair_lines=audio_data`
  - 실제 데이터 기준 profile/training 재생성:
    - `CAMERA_AUDIO_REALTIME_PIPELINE_RUN status=ok reason=forced sync_pairs=1853 training_pairs=1853 audio_processed=11`
    - `CAMERA_AUDIO_TRAINING_PIPELINE_WRITTEN status=ready pairs=1853`
  - `data/rowData`의 `.task` 파일 수 0개 확인.
  - `data/runtimeTasks/camera-audio-detector-latest.task` 존재 확인.
  - `data/pairArchives/camera-audio-pairs-20260630-192611.jsonl` 존재 확인.
  - active `data/camera-audio-pairs.jsonl` 크기 1579378바이트 확인.
  - profile/manifest에서 `AppData\Local\Temp`가 검색되지 않는 것 확인.
  - `Audio/audio detector/audio_profile.json`의 실제 interpretation 값 확인:
    - `total_audio_vectors=2781`
    - `confirmed_speech_vectors=377`
    - `overlay_observation_vectors=2404`
  - `Camera/motion detector/motion_profile.json`의 실제 face precision 값 확인:
    - `face_precision.v3_face_part_count=505`
    - `face_precision.actual_face_detection_rate=0.120792`
    - `mediapipe_face_landmarker.sample_model_exists=true`
    - `mediapipe_face_landmarker.python_dependency_available=false`
    - `mediapipe_face_landmarker.default_enabled=false`
    - `mediapipe_face_landmarker.status=not_ready`
  - `Audio/audio detector/audio_profile.json`의 live/offline processing contract 확인:
    - `processing_contract.live_detection_path=raw_pcm16_microphone_chunks`
    - `processing_contract.live_detection_uses_filtered_wav=false`
    - `processing_contract.not_stt=true`
    - `processing_contract.not_semantic_or_emotion_analysis=true`
  - `Transform/audio_transform_profile.json`과 `data/audio-transform-manifest.jsonl`의 재현성 contract 확인:
    - `reproducibility_contract.profile_changes_transform_output=true`
    - `reproducibility_contract.manifest_snapshot_field=transform_profile_snapshot`
    - `latest_manifest_records=19`
  - `analyzer/training_artifacts/training_manifest.json`의 실제 sync validation 값 확인:
    - motion eligible 1853, invalid 0
    - audio eligible 2781, invalid 0
    - missing timestamp 0
    - missing session id 0
  - `analyzer/training_artifacts/training_manifest.json`의 실제 `pair_quality.audio_reuse` 값 확인:
    - paired 1853
    - unique audio 287
    - reused audio 271
    - max reuse 20
    - reuse rate 0.845116
  - `analyzer/realtime_pipeline_state.json`의 마지막 source snapshot에 `content_hash`가 있고 `legacy_session_files_included=false`인 것 확인.
  - 41~45번 작업 후 추가 컴파일:
    - `python -m py_compile Camera/motion detector/motion_tracker_feature.py Audio/audio detector/audio_detector_feature.py analyzer/training_pipeline.py Camera/motion detector/verify_motion_core.py Audio/audio detector/verify_audio_detector.py analyzer/verify_training_pipeline.py`
  - 41~45번 작업 후 verifier 재실행:
    - `PY_MOTION_CORE_VERIFICATION_PASSED schema=track_vector_v3 layers=v2_1_body_parts,v2_2_object,v3_face_parts optimized=semantic_cache sync=monotonic_ns`
    - `AUDIO_DETECTOR_VERIFICATION_PASSED speech=True pair_lines=audio_data`
    - `CAMERA_AUDIO_TRAINING_PIPELINE_VERIFICATION_PASSED pairs=8 models=motion+audio+sync task=runtimeTasks`
    - `ROOT_MOTION_ANALYSIS_VERIFICATION_PASSED schema=track_vector_v3 person_records=4 non_person_records=3 learning=coverage sync=monotonic_ns`
    - `ROOT_AUDIO_ANALYSIS_VERIFICATION_PASSED records=2 overlay_observations=1 filtered_wavs=1 transform_profile=ok`
    - `CAMERA_AUDIO_ANALYZER_VERIFICATION_PASSED sync_pairs=3 sync_rate=1.0 profiles=motion+audio`
    - `CAMERA_AUDIO_REALTIME_PIPELINE_VERIFICATION_PASSED force=ok skip=ok changed=ok transform=ok`
  - 41~45번 작업 후 실제 training 산출물 재생성:
    - `CAMERA_AUDIO_TRAINING_PIPELINE_WRITTEN status=ready pairs=1853`
    - `training_manifest.json`, motion/audio/sync weight JSON, latest runtime `.task`에서 `role=bounded_confidence_adjustment`, `not_neural_network=True` 확인.
  - 41~45번 작업 후 live-test 재실행:
    - `LIVE_CAMERA_AUDIO_TEST_RESULT status=ok artifact_scope=bounded_test duration=15.42s camera_index=0 backend=MSMF audio_device=2 audio_devices=4 audio_selection_basis=filtered_recordable_candidate requested_audio_device=None requested_audio_honored=None frames=444 motion_vectors=12 person_tracks=4 micro_face_vectors=4 audio_chunks=233 audio_vectors=233 speech_chunks=0 audio_peak=2.6184% audio_rms=0.3684% audio_callback_chunks=233 audio_expected_chunks=233 audio_queue_limit=256 audio_queue_max_depth=5 audio_queue_remaining=0 audio_drain_complete=true audio_overflows=0 analyzer=ok`
    - 생성 WAV: `data/testData/liveTests/rowData/live-camera-audio-test-20260630-212214.wav`
    - test pair JSONL: `data/testData/liveTests/camera-audio-pairs.jsonl`
    - production `data/camera-audio-pairs.jsonl` 크기 1579378바이트 유지.
  - 41~45번 작업 후 live-test JSONL readback:
    - 최신 track: `selected_source=runtime_task_package`, `role=bounded_confidence_adjustment`, `environment_dependent=True`
    - 최신 audio: `selected_source=runtime_task_package`, `role=bounded_confidence_adjustment`, `basis=rms_peak_zcr_signal_proxy`
    - face micro: `measurement=bounded_roi_frame_diff`, expression/emotion/gaze 아님.
  - 41~45번 작업 후 `cmd /c "CameraInterface.cmd doctor"`:
    - `WORKSPACE_CONTRACT_VERIFICATION_PASSED git=fallback local_only=ok live_test=testData`
    - `LAUNCHER_CONTRACT_VERIFICATION_PASSED python_info=ok foreground=ok gpu_guard=ok active_paths=ok`
    - `PROFILE_AUTOMATION_VERIFICATION_PASSED status=ok records=509`
    - `PY_MOTION_CORE_VERIFICATION_PASSED schema=track_vector_v3 ...`
    - `ROOT_MOTION_ANALYSIS_VERIFICATION_PASSED schema=track_vector_v3 ...`
    - `ROOT_AUDIO_ANALYSIS_VERIFICATION_PASSED records=2 overlay_observations=1 filtered_wavs=1 transform_profile=ok`
    - `CAMERA_AUDIO_ANALYZER_VERIFICATION_PASSED sync_pairs=3 sync_rate=1.0 profiles=motion+audio`
    - `AUDIO_VOICE_TRANSFORM_VERIFICATION_PASSED raw=rowData filtered=filteringData profile=adaptive wav=pcm16`
    - `CAMERA_AUDIO_REALTIME_PIPELINE_VERIFICATION_PASSED force=ok skip=ok changed=ok transform=ok`
    - `CAMERA_AUDIO_TRAINING_PIPELINE_VERIFICATION_PASSED pairs=8 models=motion+audio+sync task=runtimeTasks`
    - `MIKE_INPUTER_VERIFICATION_PASSED devices=2 wav_frames=160 detector=ok`
    - `AUDIO_DETECTOR_VERIFICATION_PASSED speech=True pair_lines=audio_data`
  - 46~50번 작업 후 추가 컴파일:
    - `python -m py_compile Camera/camera input/verify_live_camera_audio.py Transform/audio_voice_transform.py analyzer/run_realtime_pipeline.py analyzer/audio_analysis.py analyzer/storage_policy.py analyzer/verify_storage_policy.py analyzer/verify_workspace_contracts.py analyzer/verify_launcher_contracts.py Transform/verify_audio_voice_transform.py analyzer/verify_realtime_pipeline.py analyzer/verify_audio_analysis.py`
  - 46~50번 작업 후 verifier 재실행:
    - `STORAGE_POLICY_VERIFICATION_PASSED automatic_delete=false production_test_wavs=10 production_test_filtered_wavs=10`
    - `AUDIO_VOICE_TRANSFORM_VERIFICATION_PASSED raw=rowData filtered=filteringData profile=adaptive wav=pcm16`
    - `CAMERA_AUDIO_REALTIME_PIPELINE_VERIFICATION_PASSED force=ok skip=ok changed=ok transform=ok`
    - `ROOT_AUDIO_ANALYSIS_VERIFICATION_PASSED records=2 overlay_observations=1 filtered_wavs=1 transform_profile=ok`
    - `WORKSPACE_CONTRACT_VERIFICATION_PASSED git=fallback local_only=ok live_test=testData storage=ok paths=ok`
    - `LAUNCHER_CONTRACT_VERIFICATION_PASSED python_info=ok foreground=ok gpu_guard=ok active_paths=ok storage=ok`
  - 46~50번 작업 후 storage report:
    - `STORAGE_POLICY_REPORT schema=camera_interface_storage_report_v1 total_tracked_bytes=68717581 production_test_wavs=10 production_test_filtered_wavs=10 automatic_delete_enabled=false default_action=preserve_local_evidence`
  - 46~50번 작업 후 실제 production realtime pipeline 강제 갱신:
    - `CAMERA_AUDIO_REALTIME_PIPELINE_RUN status=ok reason=forced sync_pairs=1853 training_pairs=1853 audio_processed=1`
    - `analyzer/realtime_pipeline_state.json`: `ignored_test_wav_count=10`, `snapshot_has_live_test=false`
    - `Audio/audio detector/audio_profile.json`: `filtered_audio.ignored_test_wav_count=10`, `filtered_audio.wav_count=1`, `filtered_audio.readable_wav_count=1`
  - 46~50번 작업 후 `cmd /c "CameraInterface.cmd doctor"`:
    - `WORKSPACE_CONTRACT_VERIFICATION_PASSED git=fallback local_only=ok live_test=testData storage=ok paths=ok`
    - `LAUNCHER_CONTRACT_VERIFICATION_PASSED python_info=ok foreground=ok gpu_guard=ok active_paths=ok storage=ok`
    - `STORAGE_POLICY_VERIFICATION_PASSED automatic_delete=false production_test_wavs=10 production_test_filtered_wavs=10`
    - `PROFILE_AUTOMATION_VERIFICATION_PASSED status=ok records=509`
    - `PY_MOTION_CORE_VERIFICATION_PASSED schema=track_vector_v3 ...`
    - `ROOT_MOTION_ANALYSIS_VERIFICATION_PASSED schema=track_vector_v3 ...`
    - `ROOT_AUDIO_ANALYSIS_VERIFICATION_PASSED records=2 overlay_observations=1 filtered_wavs=1 transform_profile=ok`
    - `CAMERA_AUDIO_ANALYZER_VERIFICATION_PASSED sync_pairs=3 sync_rate=1.0 profiles=motion+audio`
    - `AUDIO_VOICE_TRANSFORM_VERIFICATION_PASSED raw=rowData filtered=filteringData profile=adaptive wav=pcm16`
    - `CAMERA_AUDIO_REALTIME_PIPELINE_VERIFICATION_PASSED force=ok skip=ok changed=ok transform=ok`
    - `CAMERA_AUDIO_TRAINING_PIPELINE_VERIFICATION_PASSED pairs=8 models=motion+audio+sync task=runtimeTasks`
    - `MIKE_INPUTER_VERIFICATION_PASSED devices=2 wav_frames=160 detector=ok`
    - `AUDIO_DETECTOR_VERIFICATION_PASSED speech=True pair_lines=audio_data`
  - 46~50번 작업 후 live-test 재실행:
    - `LIVE_CAMERA_AUDIO_TEST_RESULT status=ok artifact_scope=bounded_test duration=15.36s camera_index=0 backend=MSMF audio_device=2 audio_devices=4 audio_selection_basis=filtered_recordable_candidate requested_audio_device=None requested_audio_honored=None frames=450 motion_vectors=0 person_tracks=0 micro_face_vectors=0 audio_chunks=232 audio_vectors=232 speech_chunks=0 audio_peak=0.4425% audio_rms=0.1459% audio_callback_chunks=232 audio_expected_chunks=232 audio_queue_limit=256 audio_queue_max_depth=2 audio_queue_remaining=0 audio_drain_complete=true audio_overflows=0 analyzer=ok`
    - 생성 WAV: `data/testData/liveTests/rowData/live-camera-audio-test-20260630-213958.wav`
    - health JSON: `data/testData/liveTests/last-live-test-result.json`
    - health readback: `schema=live_camera_audio_current_run_v1`, `current_run_only=True`, `requires_rerun_for_current_device_claim=True`, `does_not_prove_long_running_gui_feel=True`, `queue_drain_is_required_for_runtime_health=True`

## 추가 해결된 부분 - 2026-06-30 22:08 얼굴 세부 ROI 인식률 보강

- 문제:
  - 안경을 벗고 실제 장치로 확인했을 때 눈, 코, 입 ROI가 너무 자주 proportional fallback에 머물렀다.
  - 첫 live-test에서는 person 246개 중 actual face detection 15개, eye-pair detail refinement 0개로 확인되어 눈 기준 세부 보정이 실제 장치에서 발동하지 않았다.
- 해결:
  - OpenCV Haar 얼굴 검출을 `haarcascade_frontalface_default.xml` 하나가 아니라 `frontalface_alt2`, `frontalface_alt`, `frontalface_alt_tree`, `profileface`, mirrored profile까지 순차 시도하도록 확장했다.
  - 눈 검출도 `haarcascade_eye.xml`, `eye_tree_eyeglasses`, `lefteye_2splits`, `righteye_2splits` 후보를 합쳐 중복 제거 후 좌/우 eye pair를 고르게 했다.
  - eye pair가 잡히면 `left_iris`, `right_iris`, `nose_bridge`, `nose_tip`, `mouth`, `upper_lip`, `lower_lip`를 눈 중심/눈 거리 기반으로 다시 계산하고 `detail_refinement.source=opencv_haar_eye_pair_geometry`를 저장한다.
  - `face_refinement_interval_frames=3`, `face_refinement_max_per_frame=3`, `face_detail_eye_anchor_enabled=true`를 motion profile 추천값과 런타임 기본값에 반영했다.
  - production 입력이 비어 있을 때 analyzer가 기존 `ok` motion profile을 `no_track_vectors`로 덮어쓰지 않도록 보존 로직을 추가했다.
- 검증:
  - `python -m py_compile Camera/motion detector/motion_tracker_feature.py Camera/motion detector/verify_motion_core.py analyzer/motion_analysis.py analyzer/verify_motion_analysis.py`
  - `PY_MOTION_CORE_VERIFICATION_PASSED schema=track_vector_v3 layers=v2_1_body_parts,v2_2_object,v3_face_parts optimized=semantic_cache sync=monotonic_ns`
  - `ROOT_MOTION_ANALYSIS_VERIFICATION_PASSED schema=track_vector_v3 person_records=4 non_person_records=3 learning=coverage sync=monotonic_ns`
  - `cmd /c "CameraInterface.cmd doctor"`:
    - `PROFILE_AUTOMATION_VERIFICATION_PASSED status=ok records=406`
    - motion/audio/analyzer/training verifier 전체 통과.
  - `cmd /c "CameraInterface.cmd live-test --duration 15 --analyze-after"`:
    - `LIVE_CAMERA_AUDIO_TEST_RESULT status=ok duration=15.38s frames=308 motion_vectors=390 person_tracks=295 micro_face_vectors=295 audio_vectors=232 speech_chunks=19 analyzer=ok`
    - 최신 live-test JSONL readback: `track=390`, `person=295`, `face=295`, `actual=212`, `detail=77`, `anchor=77`.
    - sample detail: `source=opencv_haar_eye_pair_geometry`, `final_label=geometry_refinement_not_landmark`, `mouth/nose_tip/left_iris` box 저장 확인.
- 남은 한계:
  - 이 보강은 OpenCV Haar + geometry ROI 개선이다. MediaPipe 478 landmark 기반의 실제 눈/코/입 keypoint 인식은 아니다.
  - `detail_refinement`은 “최종 표정/시선/감정 인식”으로 해석하면 안 된다.

## 추가 해결된 부분 - 2026-06-30 22:44 선택적 face debug crop 증거 저장

- 문제:
  - 벡터는 가볍지만 실패/불확실한 얼굴 ROI가 실제 픽셀에서 왜 실패했는지 확인하기 어렵다.
  - 모든 프레임을 픽셀로 저장하면 저장공간/I/O/개인정보 위험이 커진다.
- 해결:
  - 기본 runtime/profile에서는 `face_debug_crop_enabled=false`로 유지한다.
  - bounded live-test에서는 `face_debug_crop_enabled=true`로 override하고 `data/testData/liveTests/faceDebugCrops/<timestamp>/session-<id>` 아래에 작은 ROI crop만 저장한다.
  - 저장 조건은 불확실한 얼굴 ROI에 한정한다:
    - `estimated_proportional_roi`
    - `actual_face_detection=false`
    - face refinement 미검출/누락
    - eye-pair detail 미생성
  - 저장 대상은 전체 프레임이 아니라 `face`, `left_eye`, `right_eye`, `nose_tip`, `mouth` crop이다.
  - JSONL vector에는 이미지 바이트를 넣지 않고 `v3_face_parts.debug_crop`에 crop 경로, 이유, meta path만 저장한다.
  - analyzer `face_precision`에 `debug_crop_count`, `debug_crop_rate`, `debug_crop_reason_counts`, `debug_crop_contract`를 추가해 self-learning/재검증 후보로 집계할 수 있게 했다.
- 검증:
  - `python -m py_compile Camera/motion detector/motion_tracker_feature.py Camera/motion detector/verify_motion_core.py Camera/camera input/verify_live_camera_audio.py analyzer/motion_analysis.py analyzer/verify_motion_analysis.py analyzer/verify_workspace_contracts.py`
  - `PY_MOTION_CORE_VERIFICATION_PASSED schema=track_vector_v3 layers=v2_1_body_parts,v2_2_object,v3_face_parts optimized=semantic_cache sync=monotonic_ns`
    - synthetic person frame에서 JPEG crop 생성, `debug_crop.schema=face_debug_crop_v1`, `not_full_frame=true`, `vector_keeps_only_paths=true`, `face` crop 경로 존재를 확인했다.
  - `ROOT_MOTION_ANALYSIS_VERIFICATION_PASSED schema=track_vector_v3 person_records=4 non_person_records=3 learning=coverage sync=monotonic_ns`
    - fixture에서 `debug_crop_count=1`, reason counts 집계 확인.
  - `WORKSPACE_CONTRACT_VERIFICATION_PASSED git=fallback local_only=ok live_test=testData storage=ok paths=ok`
  - `cmd /c "CameraInterface.cmd doctor"` 전체 통과:
    - `PROFILE_AUTOMATION_VERIFICATION_PASSED status=ok records=406`
    - motion/audio/analyzer/training verifier 전체 통과.
  - `cmd /c "CameraInterface.cmd live-test --duration 15 --analyze-after"` 2회 실행:
    - 1회차: `status=ok`, `frames=447`, `motion_vectors=0`, `person_tracks=0`, `face_debug_crops=0`, `audio_vectors=230`, `analyzer=ok`
    - 2회차: `status=ok`, `frames=447`, `motion_vectors=0`, `person_tracks=0`, `face_debug_crops=0`, `audio_vectors=231`, `analyzer=ok`
    - 두 live-test 모두 실제 장치 경로는 정상이나 person track이 없어 crop 발생 조건은 runtime live frame에서 발동하지 않았다.
- 남은 한계:
  - 실제 장치에서 face crop 생성까지 확인하려면 카메라 앞에서 움직임/person track이 발생하는 상태로 live-test를 다시 실행해야 한다.
  - crop은 디버그/학습 후보 증거이며, 그 자체가 MediaPipe/ONNX 학습 완료를 의미하지 않는다.

## 남은 위험 요소 요약

- 1~50번은 코드/파일 구조/문서/검증/live-test 기준으로 해결했고 `해결된 부분`으로 이동했다.
- 현재 이 파일에 기록된 미해결 번호 항목은 없다.
- live camera/audio test는 실제 장치 상태에 의존하므로 이후 장치/GUI/runtime 관련 작업 때도 매번 다시 확인한다.
