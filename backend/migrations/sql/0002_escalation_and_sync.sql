-- A conversation is handed over at most once at a time.
CREATE UNIQUE INDEX escalations_one_open_idx ON escalations (tenant_id, conversation_id)
  WHERE status <> 'resolved';
CREATE INDEX messages_time_idx ON messages (tenant_id, created_at);
CREATE INDEX agent_turns_conversation_idx ON agent_turns (tenant_id, conversation_id, created_at);
