"""Read the registered pre-migration graph for historical receipt and replay tests."""

from functools import lru_cache
from pathlib import Path

from app.schemas.research_reading import ReadingRules
from app.services.research_reading_rules import content_hash, rule_files, validate_rules


@lru_cache
def archived_rules(version):
    frozen = ReadingRules.model_validate_json(
        (Path(__file__).parent / "fixtures/research-reading-v27.rules.json").read_bytes()
    )
    assert frozen.rule_digest == "54912bded3d3856340d269cbbed8e5ed026d4ae5aa1907f40f78a39b5f52f7d3"
    assert content_hash(frozen.files) == frozen.rule_digest
    files = {name: frozen.files[name] for name in rule_files(version)}
    return validate_rules(
        ReadingRules(reader_version=version, rule_digest=content_hash(files), files=files)
    )
