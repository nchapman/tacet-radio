from pathlib import Path

from tacet_radio.config import Config, load_config


def test_defaults_when_file_missing(tmp_path):
    cfg = load_config(tmp_path / "nope.toml")
    assert cfg == Config()


def test_overrides_from_toml(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[fetch]\ntimeout = 60\n'
        '[output]\ndir = "out"\n'
        '[seeds]\ncache_dir = "cache"\n'
        '[[seed_sources]]\nname = "x"\nrepo = "https://example.com/x"\nlayout = "by-genre"\n'
    )
    cfg = load_config(path)
    assert cfg.timeout == 60
    assert cfg.output_dir == Path("out")
    assert cfg.seed_cache == Path("cache")
    assert len(cfg.seed_sources) == 1
    assert cfg.seed_sources[0].layout == "by-genre"
