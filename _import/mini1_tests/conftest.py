import os
from pathlib import Path

import pytest
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


@pytest.fixture
def master_key():
    k = os.environ.get("FLAGSMITH_API_KEY")
    if not k:
        pytest.skip("FLAGSMITH_API_KEY not set")
    return k
