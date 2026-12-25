if __name__ == "__main__":
    import sys
    from io import TextIOWrapper

    # Windows pipes can default to cp1252, which cannot encode startup messages.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")

    from .bootstrap import prepare

    try:
        prepare()
    except OSError as error:
        raise SystemExit(f"[nasus] 无法准备 Python 环境，请检查解释器和目录权限。{error.strerror}") from None

    from .launcher import main

    main()
