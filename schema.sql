CREATE TABLE IF NOT EXISTS lecturers (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, department TEXT
);
CREATE TABLE IF NOT EXISTS timetable (
  id TEXT PRIMARY KEY, lecturer_id TEXT REFERENCES lecturers(id),
  class_date DATE NOT NULL, start_time TIME NOT NULL, end_time TIME NOT NULL,
  subject TEXT NOT NULL, semester TEXT NOT NULL, section TEXT NOT NULL, room TEXT
);
CREATE TABLE IF NOT EXISTS leave_records (
  id UUID PRIMARY KEY, lecturer_id TEXT NOT NULL, leave_date DATE NOT NULL, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS substitute_leaves (
  substitute_id TEXT NOT NULL,
  leave_date DATE NOT NULL,
  status TEXT NOT NULL DEFAULT 'approved',
  PRIMARY KEY (substitute_id, leave_date)
);
CREATE TABLE IF NOT EXISTS substitutes (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, active BOOLEAN DEFAULT TRUE, eligible_subjects TEXT[]
);
CREATE TABLE IF NOT EXISTS substitute_assignments (
  id UUID PRIMARY KEY, substitute_id TEXT NOT NULL, timetable_id TEXT NOT NULL, class_date DATE NOT NULL
);
CREATE TABLE IF NOT EXISTS av_resources (
  code TEXT PRIMARY KEY, name TEXT NOT NULL, active BOOLEAN DEFAULT TRUE
);
CREATE TABLE IF NOT EXISTS av_reservations (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(), resource_code TEXT REFERENCES av_resources(code),
  room TEXT, reservation_date DATE NOT NULL, start_time TIME NOT NULL, end_time TIME NOT NULL, status TEXT DEFAULT 'reserved'
);
CREATE TABLE IF NOT EXISTS rooms (
  code TEXT PRIMARY KEY, name TEXT NOT NULL, active BOOLEAN DEFAULT TRUE
);
CREATE TABLE IF NOT EXISTS request_drafts (
  id UUID PRIMARY KEY, lecturer_id TEXT, request_type TEXT NOT NULL, payload JSONB NOT NULL,
  state TEXT NOT NULL, missing_fields JSONB NOT NULL DEFAULT '[]', updated_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS requests (
  id UUID PRIMARY KEY, draft_id UUID, request_type TEXT NOT NULL, payload JSONB NOT NULL,
  status TEXT NOT NULL, erp_reference TEXT, idempotency_key TEXT UNIQUE, created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS chat_sessions (
  id UUID PRIMARY KEY,
  lecturer_id TEXT,
  title TEXT NOT NULL,
  draft_id UUID,
  created_at TIMESTAMPTZ DEFAULT NOW(),
  updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS chat_messages (
  id UUID PRIMARY KEY,
  session_id UUID NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS notifications (
  id UUID PRIMARY KEY,
  lecturer_id TEXT,
  request_id UUID,
  message TEXT NOT NULL,
  read BOOLEAN DEFAULT FALSE,
  created_at TIMESTAMPTZ DEFAULT NOW()
);
