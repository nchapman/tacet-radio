from pathlib import Path

from tacet_radio.config import Config, load_config


def test_defaults_when_file_missing(tmp_path):
    cfg = load_config(tmp_path / "nope.toml")
    assert cfg == Config()


def test_overrides_from_toml(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[filter]\nmin_votes = 10\npopularity_match = "all"\n'
        '[fetch]\npage_size = 100\n'
        '[output]\ndir = "out"\n'
    )
    cfg = load_config(path)
    assert cfg.filters.min_votes == 10
    assert cfg.filters.popularity_match == "all"
    assert cfg.filters.min_clickcount == 25  # untouched default
    assert cfg.page_size == 100
    assert cfg.output_dir == Path("out")
