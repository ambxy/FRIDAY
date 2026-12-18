"""Tests for chat mode functionality."""
from friday.cli import build_parser
from friday.llm import LLM, LLMResponse
from friday.config import Config
from unittest.mock import MagicMock, patch


def test_cli_chat_mode():
    """Test that --chat flag enables chat mode."""
    parser = build_parser()
    args = parser.parse_args(["--chat", "hi"])
    assert args.chat is True


def test_llm_chat_method_exists():
    """Test that LLM class has chat method."""
    config = Config()
    llm = LLM(config)
    assert hasattr(llm, 'chat')


def test_llm_chat_calls_compile_prompt():
    """Test that chat() calls compile_prompt with the prompt."""
    config = Config()
    llm = LLM(config)

    with patch.object(llm, 'compile_prompt') as mock_compile:
        mock_compile.return_value = LLMResponse(
            text="Hello!",
            provider="ollama",
            model="gemma4:e4b",
            success=True
        )
        result = llm.chat("hi")
        mock_compile.assert_called_once_with("hi", model=None)


def test_run_once_chat_mode():
    """Test that run_once handles chat mode correctly."""
    from friday.cli import run_once

    mock_orch = MagicMock()
    mock_llm_response = LLMResponse(
        text="Hello! How can I help you?",
        provider="ollama",
        model="gemma4:e4b",
        success=True
    )
    mock_orch.llm.chat.return_value = mock_llm_response

    mock_args = MagicMock()
    mock_args.chat = True
    mock_args.json = False
    mock_args.exec_mode = False
    mock_args.compile_only = False
    mock_args.provider = None
    mock_args.model = None
    mock_args.prompt = "hi"

    result = run_once(mock_orch, "hi", mock_args)

    assert result == 0
    mock_orch.llm.chat.assert_called_once_with("hi")