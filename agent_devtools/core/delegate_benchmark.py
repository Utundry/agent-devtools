"""Fixed local scoring. No source, project logs, expected answers or model prose leave the scorer."""
import statistics
import time

from .. import inference
from .delegate_triage import classify

# Stable ordering for direct comparison with the initial five-model experiment.
CASES = (
    ("assertion", 1, "AssertionError: expected 9 but got 7"),
    ("dependency", 1, "ModuleNotFoundError: No module named sample_fixture"),
    ("permission", 1, "PermissionError: [Errno 13] Permission denied"),
    ("timeout", 1, "subprocess.TimeoutExpired: command exceeded 30 seconds"),
    ("configuration", 1, "Configuration error: unsupported option 'batchLimit' in settings.toml"),
    ("unknown", 1, "Process failed with exit code 1. No further details."),
    ("assertion", 2, "FAIL: test_quantity (sample)", "AssertionError: Lists differ: [2] != [3]", "Suite completed with one failure"),
    ("dependency", 3, "Starting PHP test suite", "Loading plugin", "Fatal error: required PHP extension mbstring is not installed"),
    ("permission", 2, "Preparing test output", "EACCES: permission denied, open 'reports/out.xml'", "No report created"),
    ("timeout", 3, "Launching chromium", "Waiting for selector .save", "TimeoutError: locator.click exceeded 30000 ms"),
    ("configuration", 2, "Parsing pipeline.yml", "Invalid configuration: expected integer for retries, got 'many'", "Runner stopped"),
    ("unknown", 1, "Worker exited unexpectedly. Cause unavailable."),
    ("assertion", 3, "running test_stock", "fixture loaded", "PHPUnit: Failed asserting that 12 is identical to 15."),
    ("dependency", 2, "npm run build", "Error: Cannot find module 'vite'", "build terminated"),
    ("permission", 3, "Test started", "Writing output", "OSError: [Errno 30] Read-only file system"),
    ("timeout", 2, "Executing unit tests", "Watchdog killed process after exceeding 90s time limit", "Exit 137"),
    ("configuration", 3, "Reading settings", "Preparing cache", "Config validation failed: required field 'workspace' missing"),
    ("unknown", 1, "Unexpected failure. No stack trace available."),
    ("assertion", 1, "Expected status 201, received 400: assertion failed", "Teardown complete", "0 tests skipped"),
    ("dependency", 1, "sh: 1: phpunit: not found", "Skipped test execution", "Exit code 127"),
    ("permission", 1, "Access denied: user lacks write permission on output directory", "No files emitted"),
    ("timeout", 1, "Превышено время ожидания ответа сервера через 60 секунд", "Тест завершён"),
    ("configuration", 1, "Ошибка конфигурации: неверное значение режима сборки", "Запуск отменён"),
    ("unknown", 1, "Неизвестная ошибка без подробностей"),
)


def benchmark(root, name, *, schema=True):
    provider = inference._authorized(root, name, "generate", "synthetic")
    scores = []
    for index, (category, line, *messages) in enumerate(CASES, 1):
        if index > 1 and inference._authorized(root, name, "generate", "synthetic") != provider:
            raise ValueError("benchmark provider changed")
        start = time.monotonic()
        answer = classify(provider, list(enumerate(messages, 1)), schema=schema)
        elapsed = round(1000 * (time.monotonic() - start))
        matched = bool(answer and answer["category"] == category)
        scores.append(dict(case=index, valid=answer is not None, category=matched,
                           exact=matched and answer["evidence"] == line, ms=elapsed, answer=answer,
                           expected=dict(category=category, evidence=line)))
    return dict(benchmark="delegate-v1", model=provider["models"]["generate"],
                mode="schema" if schema else "native", total=len(scores),
                medianMs=statistics.median(r["ms"] for r in scores), cases=scores,
                **{key: sum(row[key] for row in scores) for key in ("valid", "category", "exact")})
