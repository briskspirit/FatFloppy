"""Keep sector tracing opt-in and isolate global logger state in a subprocess."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "setting,trace", [(None, False), ("invalid", False), ("debug", True)]
)
def test_default_logging_and_trace_override(tmp_path, setting, trace):
    env = dict(os.environ, HOME=str(tmp_path), LOCALAPPDATA=str(tmp_path))
    env["PYTHONPATH"] = os.pathsep.join(sys.path)
    env.pop("FATFLOPPY_LOG_LEVEL", None)
    if setting:
        env["FATFLOPPY_LOG_LEVEL"] = setting
    program = """
from fatfloppy.core.utils.logging_config import get_logger, setup_logger
setup_logger()
setup_logger()
logger = get_logger("test")
logger.info("Image selected")
logger.debug("Reading sector")
"""
    result = subprocess.run(
        [sys.executable, "-c", program],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    (logfile,) = tmp_path.rglob("*.log")
    for output in (result.stdout, logfile.read_text()):
        assert output.count("Image selected") == 1
        assert output.count("Reading sector") == int(trace)
