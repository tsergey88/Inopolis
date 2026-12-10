"""Проверки файлов развертывания."""

from src.config import PROJECT_ROOT


def read_pins(path) -> dict[str, str]:
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            name, version = line.split("==")
            pins[name] = version
    return pins


def test_runtime_requirements_match_main_requirements():
    """В образе стоят те же версии библиотек, на которых проект проверен."""
    main = read_pins(PROJECT_ROOT / "requirements.txt")
    runtime = read_pins(PROJECT_ROOT / "deployment" / "requirements-runtime.txt")

    assert runtime
    for name, version in runtime.items():
        assert main.get(name) == version, name


def test_pipeline_requirements_match_main_requirements():
    main = read_pins(PROJECT_ROOT / "requirements.txt")
    pipeline = read_pins(PROJECT_ROOT / "deployment" / "requirements-pipeline.txt")

    # Без библиотек разбора каталоги магнитов не обновятся из сети.
    assert {"scikit-learn", "skl2onnx", "requests", "pdfplumber", "beautifulsoup4"} <= set(pipeline)
    for name, version in pipeline.items():
        assert main.get(name) == version, name


def test_runtime_image_does_not_need_training_libraries():
    runtime = read_pins(PROJECT_ROOT / "deployment" / "requirements-runtime.txt")

    assert "onnxruntime" in runtime
    assert not {"scikit-learn", "skl2onnx", "jupyter", "matplotlib"} & set(runtime)


def test_models_runtime_file_matches_requirements():
    """Версии для выполнения моделей в models/runtime.txt совпадают с проектом."""
    main = read_pins(PROJECT_ROOT / "requirements.txt")
    runtime = read_pins(PROJECT_ROOT / "models" / "runtime.txt")

    assert runtime == {name: main[name] for name in ("numpy", "onnxruntime")}
