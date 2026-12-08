CREATE TABLE IF NOT EXISTS zingers_games (
  id INTEGER PRIMARY KEY,
  guild_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('open','active','finished')),
  max_rounds INTEGER NOT NULL DEFAULT 5,
  clean_only INTEGER NOT NULL DEFAULT 0 CHECK (clean_only IN (0, 1)),
  channel_id INTEGER NOT NULL,
  lobby_message_id INTEGER,
  created_by INTEGER NOT NULL,
  host_id INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS zingers_one_current_game_per_guild
  ON zingers_games(guild_id) WHERE status != 'finished';

CREATE TABLE IF NOT EXISTS zingers_players (
  id INTEGER PRIMARY KEY,
  game_id INTEGER NOT NULL REFERENCES zingers_games(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL,
  joined_at TEXT NOT NULL,
  left_at TEXT,
  UNIQUE(game_id, user_id)
);

CREATE TABLE IF NOT EXISTS zingers_rounds (
  id INTEGER PRIMARY KEY,
  game_id INTEGER NOT NULL REFERENCES zingers_games(id) ON DELETE CASCADE,
  number INTEGER NOT NULL,
  prompt TEXT NOT NULL,
  started_at TEXT NOT NULL,
  answer_deadline_at TEXT NOT NULL,
  answer_message_id INTEGER,
  answer_closed_at TEXT,
  vote_deadline_at TEXT,
  vote_message_id INTEGER,
  eligible_voters INTEGER,
  closed_at TEXT,
  outcome TEXT CHECK (outcome IN ('voted','no_answers','one_answer','abandoned'))
);
CREATE UNIQUE INDEX IF NOT EXISTS zingers_round_number
  ON zingers_rounds(game_id, number) WHERE outcome IS NOT 'abandoned';
CREATE INDEX IF NOT EXISTS zingers_open_answering
  ON zingers_rounds(answer_deadline_at)
  WHERE answer_closed_at IS NULL AND closed_at IS NULL;
CREATE INDEX IF NOT EXISTS zingers_open_voting
  ON zingers_rounds(vote_deadline_at)
  WHERE vote_deadline_at IS NOT NULL AND closed_at IS NULL;

CREATE TABLE IF NOT EXISTS zingers_answers (
  id INTEGER PRIMARY KEY,
  round_id INTEGER NOT NULL REFERENCES zingers_rounds(id) ON DELETE CASCADE,
  player_id INTEGER NOT NULL REFERENCES zingers_players(id) ON DELETE CASCADE,
  answer TEXT,
  position INTEGER,
  UNIQUE(round_id, player_id)
);

CREATE TABLE IF NOT EXISTS zingers_votes (
  round_id INTEGER NOT NULL REFERENCES zingers_rounds(id) ON DELETE CASCADE,
  voter_id INTEGER NOT NULL REFERENCES zingers_players(id) ON DELETE CASCADE,
  answer_id INTEGER NOT NULL REFERENCES zingers_answers(id) ON DELETE CASCADE,
  cast_at TEXT NOT NULL,
  PRIMARY KEY (round_id, voter_id)
);
