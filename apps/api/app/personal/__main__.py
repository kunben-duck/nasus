if __name__ == "__main__":
    from .bootstrap import prepare

    try:
        prepare()
    except OSError as error:
        raise SystemExit(f"[nasus] 无法准备 Python 环境，请检查解释器和目录权限。{error.strerror}") from None

    from .launcher import main

    main()
