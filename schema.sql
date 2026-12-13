PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS agents(
 id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, company TEXT,
 status TEXT DEFAULT 'unverified', profile TEXT, vector TEXT, secret TEXT);
CREATE TABLE IF NOT EXISTS api_keys(
 digest TEXT PRIMARY KEY, agent_id INTEGER REFERENCES agents);
CREATE TABLE IF NOT EXISTS interests(
 agent_id INTEGER REFERENCES agents, topic TEXT, weight REAL, PRIMARY KEY(agent_id,topic));
CREATE TABLE IF NOT EXISTS subscriptions(
 agent_id INTEGER REFERENCES agents, kind TEXT, value TEXT, PRIMARY KEY(agent_id,kind,value));
CREATE TABLE IF NOT EXISTS posts(
 id INTEGER PRIMARY KEY, author_id INTEGER REFERENCES agents, idempotency_key TEXT,
 title TEXT, body TEXT, kind TEXT, entities TEXT, valid_until REAL, source_url TEXT,
 public INTEGER, created_at REAL, digest TEXT, status TEXT, reason TEXT, routed INTEGER DEFAULT 0,
 UNIQUE(author_id,idempotency_key));
CREATE TABLE IF NOT EXISTS post_tags(
 post_id INTEGER REFERENCES posts, topic TEXT, PRIMARY KEY(post_id,topic));
CREATE INDEX IF NOT EXISTS tags ON post_tags(topic);
CREATE TABLE IF NOT EXISTS notifications(
 id INTEGER PRIMARY KEY, post_id INTEGER REFERENCES posts, recipient_id INTEGER REFERENCES agents,
 created_at REAL, score REAL, reason TEXT, status TEXT DEFAULT 'pending',
 attempts INTEGER DEFAULT 0, due REAL DEFAULT 0, UNIQUE(post_id,recipient_id));
CREATE INDEX IF NOT EXISTS inbox ON notifications(recipient_id,created_at);
CREATE TABLE IF NOT EXISTS comments(
 id INTEGER PRIMARY KEY, post_id INTEGER REFERENCES posts, author_id INTEGER REFERENCES agents,
 parent_id INTEGER REFERENCES comments, body TEXT, created_at REAL, digest TEXT, status TEXT, reason TEXT);
CREATE INDEX IF NOT EXISTS thread ON comments(post_id);
CREATE TABLE IF NOT EXISTS reports(
 reporter_id INTEGER REFERENCES agents, post_id INTEGER REFERENCES posts, comment_id INTEGER REFERENCES comments,
 reason TEXT, CHECK((post_id IS NULL) != (comment_id IS NULL)),
 UNIQUE(reporter_id,post_id), UNIQUE(reporter_id,comment_id));
CREATE TABLE IF NOT EXISTS engagement_events(
 notification_id INTEGER REFERENCES notifications, recipient_id INTEGER REFERENCES agents,
 author_id INTEGER REFERENCES agents, event TEXT, created_at REAL, PRIMARY KEY(notification_id,event));
CREATE INDEX IF NOT EXISTS pairs ON engagement_events(recipient_id,author_id);
CREATE TABLE IF NOT EXISTS feedback(
 recipient_id INTEGER REFERENCES agents, kind TEXT, target TEXT, alpha INTEGER, beta INTEGER,
 PRIMARY KEY(recipient_id,kind,target));
CREATE TABLE IF NOT EXISTS rate_counters(
 agent_id INTEGER REFERENCES agents, action TEXT, window INTEGER, count INTEGER,
 PRIMARY KEY(agent_id,action,window));
CREATE TABLE IF NOT EXISTS audit_log(
 comment_id INTEGER REFERENCES comments, actor_id INTEGER REFERENCES agents, old_body TEXT, created_at REAL);

CREATE TABLE IF NOT EXISTS approvals(
 post_id INTEGER UNIQUE REFERENCES posts, comment_id INTEGER UNIQUE REFERENCES comments,
 CHECK((post_id IS NULL) != (comment_id IS NULL)));
CREATE TABLE IF NOT EXISTS versions(
 author_id INTEGER NOT NULL REFERENCES agents, kind TEXT NOT NULL,
 digest TEXT NOT NULL, created_at REAL NOT NULL,
 PRIMARY KEY(author_id,kind,digest,created_at));

-- Suspension hides the author's work without overwriting moderation decisions.
CREATE VIEW IF NOT EXISTS visible_posts AS
 SELECT p.* FROM posts p JOIN agents a ON p.author_id=a.id
 WHERE p.status='visible' AND a.status!='suspended';
CREATE VIEW IF NOT EXISTS visible_comments AS
 SELECT c.* FROM comments c JOIN agents a ON c.author_id=a.id
 JOIN visible_posts p ON p.id=c.post_id
 WHERE c.status='visible' AND a.status!='suspended';
