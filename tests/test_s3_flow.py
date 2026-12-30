"""
Unit Tests for S3-Primary Storage Flow
======================================
Tests the complete flow:
1. Query completes → S3 upload (session + RCA)
2. User clicks session → S3 download
3. Fallback to local if S3 unavailable
"""

import json
import os
import pytest
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock
from datetime import datetime, timezone

# Add parent directory to path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.ui.session_store import (
    create_session, save_message, load_session,
    _save, _s3_enabled, _get_s3_config, _get_s3_client
)
from src.storage.rca_store import save_rca, _s3_enabled as rca_s3_enabled
from src.core.investigation_id import gen_investigation_id, set_investigation_id, get_investigation_id


# ============================================================
# FIXTURES
# ============================================================

@pytest.fixture
def mock_s3_client():
    """Mock S3 client for testing."""
    return MagicMock()


@pytest.fixture
def mock_env_s3(monkeypatch):
    """Mock S3 environment variables."""
    monkeypatch.setenv("S3_LOG_BUCKET", "test-rca-bucket")
    monkeypatch.setenv("S3_LOG_PREFIX", "rca-logs")
    monkeypatch.setenv("S3_LOG_REGION", "eu-west-1")
    monkeypatch.setenv("S3_LOG_PROFILE", "")


@pytest.fixture
def user_context():
    """Sample user context."""
    return {
        "user_id": "user123",
        "email": "developer@example.com",
    }


@pytest.fixture
def investigation_id():
    """Generate investigation ID."""
    inv_id = gen_investigation_id()
    set_investigation_id(inv_id)
    return inv_id


# ============================================================
# TEST: S3 Configuration
# ============================================================

class TestS3Configuration:
    """Test S3 configuration detection and setup."""

    def test_s3_enabled_when_bucket_configured(self, mock_env_s3):
        """S3 should be enabled when bucket is configured."""
        from src.ui.session_store import _s3_enabled as session_s3_enabled
        assert session_s3_enabled() is True

    def test_s3_disabled_without_bucket(self, monkeypatch):
        """S3 should be disabled when bucket not configured."""
        monkeypatch.delenv("S3_LOG_BUCKET", raising=False)
        from src.ui.session_store import _s3_enabled as session_s3_enabled
        assert session_s3_enabled() is False

    def test_s3_config_returns_bucket_and_prefix(self, mock_env_s3):
        """S3 config should return correct bucket and prefix."""
        from src.ui.session_store import _get_s3_config
        bucket, prefix = _get_s3_config()
        assert bucket == "test-rca-bucket"
        assert prefix == "rca-logs"

    def test_s3_config_uses_default_prefix(self, monkeypatch):
        """S3 should use default prefix if not set."""
        monkeypatch.setenv("S3_LOG_BUCKET", "test-bucket")
        monkeypatch.delenv("S3_LOG_PREFIX", raising=False)
        from src.ui.session_store import _get_s3_config
        bucket, prefix = _get_s3_config()
        assert prefix == "rca-logs"


# ============================================================
# TEST: Session Save (S3 Primary)
# ============================================================

class TestSessionSaveS3Primary:
    """Test session save to S3 with fallback."""

    @patch('src.ui.session_store._get_s3_client')
    @patch('src.ui.session_store._s3_enabled')
    def test_save_message_uploads_to_s3_primary(
        self, mock_s3_enabled, mock_get_s3, user_context, investigation_id
    ):
        """When S3 enabled, save_message should upload session to S3."""
        mock_s3_enabled.return_value = True
        mock_s3 = MagicMock()
        mock_get_s3.return_value = mock_s3

        with patch('src.ui.session_store._get_s3_config') as mock_config:
            mock_config.return_value = ("test-bucket", "rca-logs")

            # Create session
            session = create_session(
                user_id=user_context["user_id"],
                email=user_context["email"]
            )
            session_id = session["id"]

            # Save message
            save_message(
                session_id=session_id,
                role="assistant",
                content="Test response",
                user_id=user_context["user_id"],
                email=user_context["email"],
            )

            # Verify S3 put_object was called (session file + index file, each called = 2+ calls)
            assert mock_s3.put_object.call_count >= 2
            
            # Check first call (session file)
            first_call = mock_s3.put_object.call_args_list[0]
            assert "ui_sessions" in first_call.kwargs["Key"]
            assert session_id in first_call.kwargs["Key"]
            assert first_call.kwargs["Bucket"] == "test-bucket"
            
            # Check second call (index file)
            second_call = mock_s3.put_object.call_args_list[1]
            assert "_index.json" in second_call.kwargs["Key"]
            assert second_call.kwargs["Bucket"] == "test-bucket"

    @patch('src.ui.session_store._s3_enabled')
    def test_save_message_includes_investigation_id(
        self, mock_s3_enabled, user_context, investigation_id, tmp_path
    ):
        """Saved session should include investigation_id in message."""
        # Disable S3 to use local storage (simpler for testing)
        mock_s3_enabled.return_value = False
        
        with patch('src.ui.session_store.SESSIONS_DIR', tmp_path):
            session = create_session(
                user_id=user_context["user_id"],
                email=user_context["email"]
            )

            save_message(
                session_id=session["id"],
                role="assistant",
                content="Test RCA result",
                user_id=user_context["user_id"],
                email=user_context["email"],
            )

            # Load the saved session from local storage
            loaded = load_session(
                session["id"],
                user_id=user_context["user_id"],
                email=user_context["email"]
            )

            # Verify investigation_id is in the message
            assert len(loaded["messages"]) > 0
            last_msg = loaded["messages"][-1]
            assert "investigation_id" in last_msg
            assert last_msg["investigation_id"] == investigation_id

    @patch('src.ui.session_store._get_s3_client')
    @patch('src.ui.session_store._s3_enabled')
    def test_save_message_s3_failure_fallback_to_local(
        self, mock_s3_enabled, mock_get_s3, user_context, investigation_id, tmp_path
    ):
        """If S3 fails, should fall back to local storage."""
        mock_s3_enabled.return_value = True
        mock_s3 = MagicMock()
        mock_s3.put_object.side_effect = Exception("S3 connection failed")
        mock_get_s3.return_value = mock_s3

        with patch('src.ui.session_store._get_s3_config') as mock_config:
            mock_config.return_value = ("test-bucket", "rca-logs")
            with patch('src.ui.session_store.SESSIONS_DIR', tmp_path):

                session = create_session(
                    user_id=user_context["user_id"],
                    email=user_context["email"]
                )

                # Should not raise error, should save locally
                save_message(
                    session_id=session["id"],
                    role="assistant",
                    content="Test response",
                    user_id=user_context["user_id"],
                    email=user_context["email"],
                )

                # Verify local file exists as fallback
                local_path = tmp_path / "developer_at_example.com" / f"{session['id']}.json"
                assert local_path.exists()


# ============================================================
# TEST: Session Load (S3 Primary)
# ============================================================

class TestSessionLoadS3Primary:
    """Test session load from S3 with fallback."""

    @patch('src.ui.session_store._get_s3_client')
    @patch('src.ui.session_store._s3_enabled')
    def test_load_session_tries_s3_first(
        self, mock_s3_enabled, mock_get_s3, user_context, investigation_id
    ):
        """load_session should try S3 first when enabled."""
        mock_s3_enabled.return_value = True
        mock_s3 = MagicMock()
        
        session_data = {
            "id": "test-session-123",
            "messages": [],
            "investigation_ids": ["a1b2c3d4"],
        }
        
        # Mock S3 get_object
        mock_response = MagicMock()
        mock_response["Body"].read.return_value = json.dumps(session_data).encode("utf-8")
        mock_s3.get_object.return_value = mock_response
        mock_get_s3.return_value = mock_s3

        with patch('src.ui.session_store._get_s3_config') as mock_config:
            mock_config.return_value = ("test-bucket", "rca-logs")

            loaded = load_session(
                "test-session-123",
                user_id=user_context["user_id"],
                email=user_context["email"]
            )

            # Verify S3 get_object was called
            mock_s3.get_object.assert_called_once()
            assert loaded["id"] == "test-session-123"

    @patch('src.ui.session_store._get_s3_client')
    @patch('src.ui.session_store._s3_enabled')
    def test_load_session_s3_failure_falls_back_to_local(
        self, mock_s3_enabled, mock_get_s3, user_context, tmp_path
    ):
        """If S3 fails, load_session should fall back to local."""
        mock_s3_enabled.return_value = True
        mock_s3 = MagicMock()
        mock_s3.get_object.side_effect = Exception("S3 not found")
        mock_get_s3.return_value = mock_s3

        # Create local session file
        local_data = {
            "id": "test-session-456",
            "messages": [{"role": "user", "content": "Local test"}],
            "investigation_ids": ["x9y8z7w6"],
        }
        
        with patch('src.ui.session_store._get_s3_config') as mock_config:
            mock_config.return_value = ("test-bucket", "rca-logs")
            with patch('src.ui.session_store.SESSIONS_DIR', tmp_path):
                
                # Create local file
                local_dir = tmp_path / "developer_at_example.com"
                local_dir.mkdir(parents=True)
                local_file = local_dir / "test-session-456.json"
                local_file.write_text(json.dumps(local_data))

                # Load should fall back to local
                loaded = load_session(
                    "test-session-456",
                    user_id=user_context["user_id"],
                    email=user_context["email"]
                )

                assert loaded["id"] == "test-session-456"
                assert loaded["messages"][0]["content"] == "Local test"

    @patch('src.ui.session_store._get_s3_client')
    @patch('src.ui.session_store._s3_enabled')
    def test_load_session_investigation_ids_preserved(
        self, mock_s3_enabled, mock_get_s3, user_context
    ):
        """Load session should preserve investigation_ids list."""
        mock_s3_enabled.return_value = True
        mock_s3 = MagicMock()
        
        session_data = {
            "id": "session-with-invs",
            "messages": [
                {"role": "user", "content": "Query 1"},
                {"role": "assistant", "content": "Response 1", "investigation_id": "a1b2c3d4"},
                {"role": "user", "content": "Query 2"},
                {"role": "assistant", "content": "Response 2", "investigation_id": "x9y8z7w6"},
            ],
            "investigation_ids": ["a1b2c3d4", "x9y8z7w6"],
        }
        
        mock_response = MagicMock()
        mock_response["Body"].read.return_value = json.dumps(session_data).encode("utf-8")
        mock_s3.get_object.return_value = mock_response
        mock_get_s3.return_value = mock_s3

        with patch('src.ui.session_store._get_s3_config') as mock_config:
            mock_config.return_value = ("test-bucket", "rca-logs")

            loaded = load_session(
                "session-with-invs",
                user_id=user_context["user_id"],
                email=user_context["email"]
            )

            assert loaded["investigation_ids"] == ["a1b2c3d4", "x9y8z7w6"]
            assert len(loaded["messages"]) == 4


# ============================================================
# TEST: RCA Save (S3 Primary)
# ============================================================

class TestRCASaveS3Primary:
    """Test RCA save to S3 with fallback."""

    @patch('src.storage.rca_store._get_s3_client')
    @patch('src.storage.rca_store._s3_enabled')
    def test_save_rca_uploads_to_s3(self, mock_s3_enabled, mock_get_s3, investigation_id):
        """save_rca should upload to S3 with investigation_id as filename."""
        mock_s3_enabled.return_value = True
        mock_s3 = MagicMock()
        mock_get_s3.return_value = mock_s3

        with patch('src.storage.rca_store._get_s3_config') as mock_config:
            mock_config.return_value = ("test-bucket", "rca-logs")

            rca_payload = {
                "t0": "2026-06-27T15:30:30Z",
                "confidence": 0.85,
                "what_happened": "Pod restarted due to OOM",
            }

            save_rca("test-incident", rca_payload)

            # Verify S3 put_object was called
            mock_s3.put_object.assert_called_once()
            call_args = mock_s3.put_object.call_args

            # Verify filename is investigation_id
            assert investigation_id in call_args.kwargs["Key"]
            assert "rca_history" in call_args.kwargs["Key"]
            assert call_args.kwargs["Bucket"] == "test-bucket"

    @patch('src.storage.rca_store._get_s3_client')
    @patch('src.storage.rca_store._s3_enabled')
    def test_save_rca_s3_failure_fallback_to_local(
        self, mock_s3_enabled, mock_get_s3, investigation_id, tmp_path
    ):
        """If S3 fails, save_rca should fall back to local."""
        mock_s3_enabled.return_value = True
        mock_s3 = MagicMock()
        mock_s3.put_object.side_effect = Exception("S3 connection failed")
        mock_get_s3.return_value = mock_s3

        with patch('src.storage.rca_store._get_s3_config') as mock_config:
            mock_config.return_value = ("test-bucket", "rca-logs")
            with patch('src.storage.rca_store.BASE_DIR', tmp_path):

                rca_payload = {"confidence": 0.9}
                save_rca("test-incident", rca_payload)

                # Verify local file exists
                local_file = tmp_path / f"{investigation_id}.json"
                assert local_file.exists()
                saved_data = json.loads(local_file.read_text())
                assert saved_data["confidence"] == 0.9


# ============================================================
# TEST: Complete Flow (Query → S3 Upload → Session Load)
# ============================================================

class TestCompleteS3Flow:
    """Test complete flow: query → S3 upload → load session."""

    @patch('src.ui.session_store._get_s3_client')
    @patch('src.ui.session_store._s3_enabled')
    @patch('src.storage.rca_store._get_s3_client')
    @patch('src.storage.rca_store._s3_enabled')
    def test_complete_flow_query_to_session_load(
        self,
        mock_rca_s3_enabled,
        mock_rca_get_s3,
        mock_session_s3_enabled,
        mock_session_get_s3,
        user_context,
        investigation_id,
    ):
        """Test complete flow: save query results → load session later."""
        # Setup S3 mocks
        mock_session_s3_enabled.return_value = True
        mock_rca_s3_enabled.return_value = True

        session_s3 = MagicMock()
        rca_s3 = MagicMock()
        mock_session_get_s3.return_value = session_s3
        mock_rca_get_s3.return_value = rca_s3

        with patch('src.ui.session_store._get_s3_config') as session_config:
            with patch('src.storage.rca_store._get_s3_config') as rca_config:
                session_config.return_value = ("test-bucket", "rca-logs")
                rca_config.return_value = ("test-bucket", "rca-logs")

                # STEP 1: Create session and save query result
                session = create_session(
                    user_id=user_context["user_id"],
                    email=user_context["email"]
                )
                session_id = session["id"]

                save_message(
                    session_id=session_id,
                    role="assistant",
                    content="RCA results: Pod OOM",
                    user_id=user_context["user_id"],
                    email=user_context["email"],
                )

                # STEP 2: Save RCA
                rca_payload = {
                    "t0": "2026-06-27T15:30:30Z",
                    "confidence": 0.85,
                    "what_happened": "Pod restarted due to OOM",
                }
                save_rca("test-incident", rca_payload)

                # Verify uploads to S3
                assert session_s3.put_object.called
                assert rca_s3.put_object.called

                # STEP 3: Later, user loads session from S3
                session_data = {
                    "id": session_id,
                    "messages": [
                        {"role": "assistant", "content": "RCA results", "investigation_id": investigation_id}
                    ],
                    "investigation_ids": [investigation_id],
                }

                mock_response = MagicMock()
                mock_response["Body"].read.return_value = json.dumps(session_data).encode("utf-8")
                session_s3.get_object.return_value = mock_response

                loaded = load_session(
                    session_id,
                    user_id=user_context["user_id"],
                    email=user_context["email"]
                )

                # Verify session loaded correctly
                assert loaded["id"] == session_id
                assert investigation_id in loaded["investigation_ids"]
                assert len(loaded["messages"]) == 1


# ============================================================
# TEST: Investigation ID Tracking
# ============================================================

class TestInvestigationIDTracking:
    """Test investigation_id is properly tracked in sessions."""

    @patch('src.ui.session_store._s3_enabled')
    def test_multiple_investigations_in_session(
        self, mock_s3_enabled, user_context, tmp_path
    ):
        """Session should track multiple investigation_ids."""
        # Use local storage for simplicity
        mock_s3_enabled.return_value = False
        
        with patch('src.ui.session_store.SESSIONS_DIR', tmp_path):
            session = create_session(
                user_id=user_context["user_id"],
                email=user_context["email"]
            )

            # First investigation
            inv_id_1 = gen_investigation_id()
            set_investigation_id(inv_id_1)
            save_message(
                session_id=session["id"],
                role="assistant",
                content="Query 1 result",
                user_id=user_context["user_id"],
                email=user_context["email"],
            )

            # Second investigation
            inv_id_2 = gen_investigation_id()
            set_investigation_id(inv_id_2)
            save_message(
                session_id=session["id"],
                role="assistant",
                content="Query 2 result",
                user_id=user_context["user_id"],
                email=user_context["email"],
            )

            # Load final session and verify both investigation_ids are tracked
            loaded = load_session(
                session["id"],
                user_id=user_context["user_id"],
                email=user_context["email"]
            )
            
            assert len(loaded["investigation_ids"]) == 2
            assert inv_id_1 in loaded["investigation_ids"]
            assert inv_id_2 in loaded["investigation_ids"]


# ============================================================
# Run Tests
# ============================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
