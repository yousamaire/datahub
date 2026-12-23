<?php
// SQLite database layer for QUARRY portal API.
// DB file lives in ./data/ which is denied to the web via .htaccess.

declare(strict_types=1);

function db(): PDO
{
    static $pdo = null;
    if ($pdo === null) {
        $dir = __DIR__ . '/data';
        if (!is_dir($dir)) {
            mkdir($dir, 0750, true);
        }
        $pdo = new PDO('sqlite:' . $dir . '/quarry.sqlite', null, null, [
            PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
        ]);
        $pdo->exec('PRAGMA journal_mode=WAL');
        $pdo->exec('PRAGMA foreign_keys=ON');
        $pdo->exec('PRAGMA busy_timeout=8000');
        db_migrate($pdo);
    }
    return $pdo;
}

function db_migrate(PDO $pdo): void
{
    $pdo->exec(<<<'SQL'
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    full_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'user',
    status TEXT NOT NULL DEFAULT 'active',
    permissions TEXT NOT NULL DEFAULT '{}',
    max_records INTEGER,
    can_paginate INTEGER NOT NULL DEFAULT 0,
    per_page INTEGER NOT NULL DEFAULT 50,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT NOT NULL UNIQUE,
    data TEXT NOT NULL,
    batch_id TEXT,
    scraped_by TEXT,
    scraped_at TEXT,
    search_query TEXT,
    business_name TEXT,
    location TEXT,
    website TEXT,
    has_social INTEGER NOT NULL DEFAULT 0,
    has_phone INTEGER NOT NULL DEFAULT 0,
    has_email INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_records_scraped_by ON records(scraped_by);
CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY,
    query TEXT,
    created_by TEXT,
    created_at TEXT,
    cnt INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (
    k TEXT PRIMARY KEY,
    v TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    username TEXT,
    query TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    progress INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
SQL);
    // Lightweight column migrations for DBs created before progress tracking
    $cols = $pdo->query('PRAGMA table_info(jobs)')->fetchAll();
    $names = array_column($cols, 'name');
    if (!in_array('progress', $names, true)) {
        $pdo->exec('ALTER TABLE jobs ADD COLUMN progress INTEGER NOT NULL DEFAULT 0');
    }
    if (!in_array('message', $names, true)) {
        $pdo->exec('ALTER TABLE jobs ADD COLUMN message TEXT NOT NULL DEFAULT \'\'');
    }
}

// ---------- settings ----------

function setting_get(string $key, string $default = ''): string
{
    $stmt = db()->prepare('SELECT v FROM settings WHERE k = ?');
    $stmt->execute([$key]);
    $row = $stmt->fetch();
    return $row ? (string)$row['v'] : $default;
}

function setting_set(string $key, string $value): void
{
    $stmt = db()->prepare('INSERT INTO settings (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v');
    $stmt->execute([$key, $value]);
}

function ensure_core_settings(): void
{
    if (setting_get('secret_key') === '') {
        setting_set('secret_key', bin2hex(random_bytes(32)));
    }
    if (setting_get('ingest_secret') === '') {
        setting_set('ingest_secret', bin2hex(random_bytes(24)));
    }
}

// ---------- users ----------

function role_defaults(string $role): array
{
    $base = [
        'view_records' => true,
        'run_scraper' => false,
        'export_csv' => false,
        'show_metrics' => false,
        'show_access_pill' => false,
        'manage_users' => false,
        'manage_settings' => false,
    ];
    switch ($role) {
        case 'admin':
            return array_fill_keys(array_keys($base), true);
        case 'manager':
            return array_merge($base, [
                'run_scraper' => true, 'export_csv' => true,
                'show_metrics' => true, 'show_access_pill' => true,
            ]);
        case 'viewer':
            return array_merge($base, []);
        default: // user
            return array_merge($base, [
                'run_scraper' => true, 'export_csv' => true, 'show_metrics' => true,
            ]);
    }
}

function normalize_permissions(string $role, ?array $raw): array
{
    $perms = role_defaults($role);
    if (is_array($raw)) {
        foreach ($perms as $k => $_) {
            if (array_key_exists($k, $raw)) {
                $perms[$k] = (bool)$raw[$k];
            }
        }
    }
    if ($role === 'admin') {
        $perms = array_fill_keys(array_keys($perms), true);
    }
    return $perms;
}

function sanitize_user(array $u): array
{
    $role = in_array($u['role'] ?? '', ['admin', 'manager', 'user', 'viewer'], true) ? $u['role'] : 'user';
    $perms = json_decode((string)($u['permissions'] ?? '{}'), true);
    return [
        'username' => $u['username'],
        'full_name' => $u['full_name'] !== '' ? $u['full_name'] : $u['username'],
        'email' => $u['email'],
        'role' => $role,
        'status' => $u['status'] !== '' ? $u['status'] : 'active',
        'auth_provider' => 'google',
        'permissions' => normalize_permissions($role, is_array($perms) ? $perms : null),
        'max_records' => $u['max_records'] === null ? null : (int)$u['max_records'],
        'can_paginate' => (bool)$u['can_paginate'],
        'per_page' => (int)($u['per_page'] ?: 50),
        'created_at' => $u['created_at'],
        'updated_at' => $u['updated_at'],
    ];
}

function user_row(string $username): ?array
{
    $stmt = db()->prepare('SELECT * FROM users WHERE username = ?');
    $stmt->execute([$username]);
    $row = $stmt->fetch();
    return $row ?: null;
}

function user_by_email(string $email): ?array
{
    $stmt = db()->prepare('SELECT * FROM users WHERE lower(email) = lower(?)');
    $stmt->execute([$email]);
    $row = $stmt->fetch();
    return $row ?: null;
}

function list_users(): array
{
    $rows = db()->query('SELECT * FROM users ORDER BY username')->fetchAll();
    $out = array_map('sanitize_user', $rows);
    usort($out, function ($a, $b) {
        if ($a['role'] === $b['role']) {
            return strcmp($a['username'], $b['username']);
        }
        return $a['role'] === 'admin' ? -1 : 1;
    });
    return $out;
}

// ---------- HMAC bearer tokens (same scheme as Python storage.py) ----------

function b64url_encode(string $data): string
{
    return rtrim(strtr(base64_encode($data), '+/', '-_'), '=');
}

function create_auth_token(string $username): string
{
    $payload = b64url_encode(json_encode(['sub' => $username, 'exp' => time() + 7 * 86400]));
    $sig = b64url_encode(hash_hmac('sha256', $payload, setting_get('secret_key'), true));
    return $payload . '.' . $sig;
}

function verify_auth_token(string $token): ?string
{
    if (substr_count($token, '.') !== 1) {
        return null;
    }
    [$payload, $sig] = explode('.', $token, 2);
    $expected = b64url_encode(hash_hmac('sha256', $payload, setting_get('secret_key'), true));
    if (!hash_equals($expected, $sig)) {
        return null;
    }
    $json = base64_decode(strtr($payload, '-_', '+/') . str_repeat('=', (4 - strlen($payload) % 4) % 4), true);
    $data = $json ? json_decode($json, true) : null;
    if (!is_array($data) || (int)($data['exp'] ?? 0) < time()) {
        return null;
    }
    $sub = strtolower(trim((string)($data['sub'] ?? '')));
    return $sub !== '' ? $sub : null;
}
