"""One immutable config text per unchanged file within a begin call."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

_view = ContextVar("begin_config_view", default=None)


@contextmanager
def config_view():
    token = _view.set({})
    try:
        yield
    finally:
        _view.reset(token)


def config_text(path: Path, *, encoding="utf-8") -> str:
    view = _view.get()
    if view is None or path.name != "agent-tools.json":
        return path.read_text(encoding=encoding)
    key = path.absolute()
    st = path.stat()
    identity = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    if key not in view or view[key][0] != identity:
        view[key] = (identity, path.read_text(encoding="utf-8"))
    text = view[key][1]
    return text.removeprefix("\ufeff") if encoding == "utf-8-sig" else text
