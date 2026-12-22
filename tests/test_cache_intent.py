import pytest

from tomato.gateway.cache_intent import informational_intent


@pytest.mark.parametrize(
    "question",
    [
        "What is the temperature in Kolkata?",
        "What is the time in Kolkata?",
        "What is the date?",
        "What is Bitcoin worth?",
        "What is the exchange rate?",
        "What is the temperature outside?",
        "What is the local time in Paris?",
        "What is the air quality in Delhi?",
        "What is Mumbai's temperature?",
        "What is Ethereum worth in INR?",
        "What is the market value of a company?",
        "What is the humidity in Sydney?",
        "Explain the temperature in London.",
        "What is the current time in Kolkata?",
        "WHAT IS THE DATE?",
    ],
)
def test_implicit_live_observations_are_not_cacheable(question):
    assert informational_intent(question) is None


@pytest.mark.parametrize(
    "question",
    [
        "Define temperature.",
        "What is the definition of temperature?",
        "What is the speed of light?",
        "What is the time complexity of binary search?",
        "Define exchange rate.",
        "What is an exchange rate?",
        "Explain how adding water to acid affects temperature.",
        "What is a quasar?",
    ],
)
def test_stable_concepts_remain_cacheable(question):
    assert informational_intent(question) is not None
