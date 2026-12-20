"""/v1/models reports the context window, so clients do not have to guess it."""


def test_entry_carries_the_window_under_every_common_name(gw_env):
    e = gw_env._public_model_entry({"id": "qwen", "created": 5, "max_model_len": 262144,
                                    "context_window": 262144, "model_path": "/secret/path"})
    assert e == {"id": "qwen", "object": "model", "created": 5, "owned_by": "munin",
                 "max_model_len": 262144, "context_length": 262144, "context_window": 262144}


def test_entry_falls_back_to_context_window_and_omits_unknown(gw_env):
    assert gw_env._public_model_entry({"id": "q", "context_window": 65536})["context_length"] == 65536
    e = gw_env._public_model_entry({"id": "q", "max_model_len": None})
    assert "context_length" not in e and e["id"] == "q"
