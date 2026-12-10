"""
TerraCase tool functions for the LiveKit voice agent.

Each function is decorated with @function_tool so the LLM can call it.
All tools call the TerraCase API using a service JWT — never direct DB access.
"""
from __future__ import annotations

from livekit.agents import function_tool, RunContext  # type: ignore[import]

from app_client import api_call


@function_tool
async def get_complaint_status(
    context: RunContext,
    complaint_reference: str,
    otp: str,
) -> str:
    """
    Get the status of a complaint after verifying the caller's identity with
    their 6-digit one-time code.

    Args:
        complaint_reference: The complainant's ACC reference number (e.g. ACC-2026-001).
        otp: The 6-digit verification code from the call notification.
    """
    result = await api_call(
        "GET",
        "/api/v1/voice/public-status",
        params={"reference": complaint_reference, "otp": otp},
    )
    if "error" in result:
        return f"I could not retrieve the complaint status: {result.get('detail', result['error'])}"
    if "detail" in result and "verification" in result["detail"].lower():
        return "The verification code did not match. Please check your code and try again."
    status = result.get("status", "unknown")
    readable = {
        "submitted": "submitted and awaiting registry review",
        "awaiting_information": "awaiting additional information from you",
        "registry_review": "currently under registry review",
        "case_registered": "registered as a formal case",
        "investigation": "under investigation",
        "adr": "referred to alternative dispute resolution",
        "resolved": "resolved",
        "closed": "closed",
    }.get(status, status.replace("_", " "))
    return f"Your complaint {complaint_reference} is currently {readable}."


@function_tool
async def record_verbal_response(
    context: RunContext,
    complaint_reference: str,
    otp: str,
    response_text: str,
) -> str:
    """
    Record a verbal information response from the complainant.

    Args:
        complaint_reference: The complainant's ACC reference number.
        otp: The 6-digit verification code.
        response_text: The complainant's verbal response to transcribe and record.
    """
    result = await api_call(
        "POST",
        "/api/v1/voice/record-response",
        json={
            "reference": complaint_reference,
            "otp": otp,
            "response": response_text,
        },
    )
    if "error" in result:
        return "I was unable to record your response. Please contact the registry directly."
    return "Thank you. Your response has been recorded and will be reviewed by the registry officer."


@function_tool
async def request_human_transfer(context: RunContext) -> str:
    """
    Transfer the caller to a human registry officer when the agent cannot help.
    Use this when the caller asks for a human, or when the query is outside
    the agent's scope (legal advice, case decisions, documents).
    """
    return (
        "I am connecting you to a registry officer now. "
        "Please hold while I transfer your call. "
        "If the transfer does not connect, please call the registry directly."
    )


@function_tool
async def end_call(context: RunContext, reason: str = "caller_ended") -> str:
    """
    End the voice call gracefully.

    Args:
        reason: Short reason code (caller_ended, consent_declined, completed, etc.)
    """
    return "Thank you for calling the Advocates Complaints Commission. Goodbye."
