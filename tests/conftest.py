from pathlib import Path

import pytest

from mooncord.config import MooncordConfig


@pytest.fixture
def sections(tmp_path: Path):
    """The default configuration plus a minimal user mooncord.cfg (snapshots: the none renderer, an empty pixel)."""
    (tmp_path / "mooncord.cfg").write_text("[connection]\nbot_token: x\n[snapshot]\nbackend: none\n")
    return MooncordConfig.load(tmp_path).sections
