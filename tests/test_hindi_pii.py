import json

import pytest

from tomato.contracts.chat import ChatRequest
from tomato.gateway.pii import cache_safe_output, protect, redact_text
from tomato.runtime import ApiError


@pytest.mark.parametrize(
    ("raw", "category"),
    [
        ("मेरा फ़ोन नंबर +९१ ९८७६५-४३२१० है।", "PHONE"),
        ("मोबाइल नंबर ९८7६5 ४3२1०", "PHONE"),
        ("आधार संख्या २३४५ ६७८९ ०१२३", "AADHAAR"),
        ("पैन नंबर ABCDE१२३४F", "PAN"),
        ("ईमेल पता उदाहरण@नमूना.भारत", "EMAIL"),
        ("मेरा ईमेल sample@example.test है।", "EMAIL"),
        ("फोन नंबर है नौ आठ सात छह पाँच चार तीन दो एक शून्य।", "PHONE"),
        ("आधार कार्ड नंबर: दो तीन चार पाँच छह सात आठ नौ शून्य एक दो तीन।", "AADHAAR"),
        ("मोबाइल नंबर: नौ ८ सात 6 पांच चार ३ दो एक जीरो", "PHONE"),
        ("संपर्क नंबर है नौ आठ सात छह पाँच चार तीन दो एक शून्य", "PHONE"),
    ],
)
def test_hindi_pii_redacted_in_gateway_request(raw, category):
    request = ChatRequest.model_validate(
        {"model": "auto", "messages": [{"role": "user", "content": raw}]}
    )
    result = protect(request)
    assert result.counts == {category: 1}
    assert f"[{category}]" in result.request.messages[0].content
    assert request.messages[0].content == raw
    assert not cache_safe_output(raw, ())
    assert redact_text(result.request.messages[0].content) == result.request.messages[0].content


@pytest.mark.parametrize(
    "safe",
    [
        "मेरे पास ५ किताबें और २ पेन हैं।",
        "दिनांक २४-१२-२०२६ है।",
        "एक दो तीन चार पाँच छह सात आठ नौ शून्य",
        "फोन नंबर छह पाँच चार तीन दो",
        "आधार संख्या दो तीन चार पाँच छह सात आठ नौ शून्य एक दो",
        "₹१५०.०० की कीमत है।",
        "फोन नंबर नौ आठ सात छह पाँच चार तीन दो एक शून्य नौ आठ सात",
    ],
)
def test_hindi_non_pii_preserves_original(safe):
    assert redact_text(safe) == safe


def test_hindi_pii_nested_and_structural():
    text = "मेरा फोन नंबर ९८७६५४३२१० है"
    nested = json.dumps({"contact": text})
    assert json.loads(redact_text(nested)) == {"contact": "मेरा फोन नंबर [PHONE] है"}
    request = ChatRequest.model_validate(
        {
            "model": "auto",
            "messages": [{"role": "user", "content": json.dumps({text: "value"})}],
        }
    )
    with pytest.raises(ApiError) as raised:
        protect(request)
    assert raised.value.code == "sensitive_structure"
