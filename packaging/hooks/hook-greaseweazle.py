"""Greaseweazle loads disk definitions via importlib.resources."""

from PyInstaller.utils.hooks import collect_data_files

hiddenimports = ["greaseweazle.data"]
datas = collect_data_files("greaseweazle.data", includes=["*.cfg"])
