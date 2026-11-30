"""Immediate terminal progress containing stage labels and numeric metadata only."""


def report_import_progress(stage: str, **counts: int) -> None:
    fields = " ".join(f"{name}={value}" for name, value in counts.items())
    print(f"[import] {stage}" + (f" {fields}" if fields else ""), flush=True)
