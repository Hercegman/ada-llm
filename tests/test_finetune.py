from ada_llm.finetune.dataset import in_test_split


def test_split_is_deterministic_and_close_to_the_share():
    groups = [f"series-demo:{n}" for n in range(2000)]
    first = [in_test_split(group, 0.1) for group in groups]
    assert first == [in_test_split(group, 0.1) for group in groups]
    assert 150 < sum(first) < 250
    assert not any(in_test_split(group, 0.0) for group in groups)
