<?php
// QUARRY Portal API — PHP + SQLite backend for shared hosting.
// All endpoints mirror backend/app.py (Flask) response shapes.

declare(strict_types=1);

require __DIR__ . '/db.php';

ensure_core_settings();

// ---------- helpers ----------

function json_out($data, int $code = 200): void
{
    http_response_code($code);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode($data, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    exit;
}

function request_body(): array
{
    $raw = file_get_contents('php://input');
    $data = json_decode($raw ?: '', true);
    return is_array($data) ? $data : [];
}

function bearer_token(): string
{
    $h = $_SERVER['HTTP_AUTHORIZATION'] ?? $_SERVER['REDIRECT_HTTP_AUTHORIZATION'] ?? '';
    if (stripos($h, 'Bearer ') === 0) {
        return trim(substr($h, 7));
    }
    return '';
}

function current_user(): ?array
{
    $token = bearer_token();
    if ($token === '') {
        return null;
    }
    $uname = verify_auth_token($token);
    if (!$uname) {
        return null;
    }
    $u = user_row($uname);
    if (!$u || $u['status'] !== 'active') {
        return null;
    }
    return sanitize_user($u);
}

function require_login(): array
{
    $u = current_user();
    if (!$u) {
        json_out(['error' => 'Authentication required.'], 401);
    }
    return $u;
}

function require_perm(array $user, string $perm): void
{
    if ($user['role'] !== 'admin' && empty($user['permissions'][$perm])) {
        json_out(['error' => 'You do not have permission for this action.'], 403);
    }
}

function str_param(array $src, string $key, string $default = ''): string
{
    return isset($src[$key]) ? trim((string)$src[$key]) : $default;
}

// ---------- records helpers ----------

function dedup_key(array $rec): string
{
    $site = strtolower(trim((string)($rec['Website'] ?? '')));
    if ($site !== '' && $site !== 'not listed' && str_starts_with($site, 'http')) {
        $host = parse_url($site, PHP_URL_HOST) ?: '';
        return preg_replace('/^www\./', '', strtolower($host));
    }
    return preg_replace('/\W+/', '', strtolower((string)($rec['Business Name'] ?? '')));
}

// SQL-level scoping: every user sees only records they scraped themselves.
// max_records (when set) caps the permitted set to the newest N, matching
// the previous array_slice behaviour.
function records_permitted_where(array $user): array
{
    $uname = strtolower((string)$user['username']);
    $maxRec = $user['max_records'];
    if ($maxRec !== null) {
        return [
            'id IN (SELECT id FROM records WHERE lower(scraped_by) = ? ORDER BY id DESC LIMIT ' . (int)$maxRec . ')',
            [$uname],
        ];
    }
    return ['lower(scraped_by) = ?', [$uname]];
}

function records_filter_clauses(array $opts): array
{
    $conds = [];
    $args = [];
    $batchId = trim((string)($opts['batch_id'] ?? ''));
    if ($batchId !== '') {
        $conds[] = 'batch_id = ?';
        $args[] = $batchId;
    }
    if (!empty($opts['only_social'])) {
        $conds[] = 'has_social = 1';
    }
    if (!empty($opts['only_contact'])) {
        $conds[] = '(has_phone = 1 OR has_email = 1)';
    }
    $q = strtolower(trim((string)($opts['search'] ?? '')));
    $q = str_replace(['%', '_'], '', $q);
    if ($q !== '') {
        $like = '%' . $q . '%';
        // data blob covers phone/email fields not present as columns
        $conds[] = '(lower(business_name) LIKE ? OR lower(location) LIKE ? OR lower(website) LIKE ? OR lower(search_query) LIKE ? OR lower(data) LIKE ?)';
        array_push($args, $like, $like, $like, $like, $like);
    }
    return [$conds, $args];
}

function count_where(string $where, array $args): int
{
    $stmt = db()->prepare('SELECT COUNT(*) c FROM records WHERE ' . $where);
    $stmt->execute($args);
    return (int)$stmt->fetch()['c'];
}

function user_batches(array $user): array
{
    // Batches are also scoped per user for every role.
    $stmt = db()->prepare('SELECT * FROM batches WHERE lower(created_by) = ? ORDER BY created_at DESC');
    $stmt->execute([strtolower((string)$user['username'])]);
    return array_map(function ($b) {
        return [
            'id' => $b['id'],
            'query' => $b['query'],
            'created_by' => $b['created_by'],
            'created_at' => $b['created_at'],
            'count' => (int)$b['cnt'],
        ];
    }, $stmt->fetchAll());
}

const CSV_COLS = [
    'Business Name', 'Location', 'Website', 'Phone Number', 'Alt Phone',
    'Public Email', 'Primary Decision-Maker', 'Role / Responsibility',
    'Personal LinkedIn', 'Alt Decision-Maker',
    'LinkedIn', 'Facebook', 'Instagram', 'Threads', 'Search Query', 'Scraped At',
];

function records_csv(array $records): string
{
    $out = fopen('php://temp', 'r+');
    fputcsv($out, CSV_COLS);
    foreach ($records as $r) {
        $row = [];
        foreach (CSV_COLS as $c) {
            $row[] = $r[$c] ?? '';
        }
        fputcsv($out, $row);
    }
    rewind($out);
    $csv = stream_get_contents($out);
    fclose($out);
    return $csv === false ? '' : $csv;
}

// ---------- GitHub API (token lives in DB settings) ----------

function gh_request(string $method, string $path, ?array $body = null)
{
    $token = setting_get('github_token');
    $repo = setting_get('github_repo', 'UmairYousafzia/portal') ?: 'UmairYousafzia/portal';
    $branch = setting_get('github_branch', 'main') ?: 'main';
    if ($token === '') {
        return ['error' => 'Search runner is not configured yet. Ask an administrator to configure it in Settings.', 'code' => 400];
    }
    $url = 'https://api.github.com/repos/' . $repo . $path;
    $ch = curl_init($url);
    curl_setopt_array($ch, [
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_CUSTOMREQUEST => $method,
        CURLOPT_TIMEOUT => 20,
        CURLOPT_HTTPHEADER => [
            'Accept: application/vnd.github+json',
            'Authorization: Bearer ' . $token,
            'X-GitHub-Api-Version: 2022-11-28',
            'Content-Type: application/json',
            'User-Agent: quarry-portal',
        ],
    ]);
    if ($body !== null) {
        curl_setopt($ch, CURLOPT_POSTFIELDS, json_encode($body));
    }
    $raw = curl_exec($ch);
    $code = (int)curl_getinfo($ch, CURLINFO_RESPONSE_CODE);
    curl_close($ch);
    $data = json_decode((string)$raw, true);
    return ['code' => $code, 'data' => is_array($data) ? $data : [], 'raw' => (string)$raw];
}

// GitHub workflow-runs lookup with a short file cache — status polling happens
// every few seconds per user, so caching avoids burning the GitHub rate limit.
function gh_runs_cached(): ?array
{
    $cacheFile = __DIR__ . '/data/.runs_cache.json';
    if (is_file($cacheFile) && (time() - filemtime($cacheFile)) < 15) {
        $cached = json_decode((string)@file_get_contents($cacheFile), true);
        if (is_array($cached)) {
            return $cached;
        }
    }
    $res = gh_request('GET', '/actions/workflows/run-scraper.yml/runs?per_page=5');
    if (($res['code'] ?? 0) !== 200) {
        return null;
    }
    $runs = $res['data']['workflow_runs'] ?? [];
    @file_put_contents($cacheFile, json_encode($runs));
    return $runs;
}

// ---------- routing ----------

$uri = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH) ?: '/';
$pos = strpos($uri, '/api/');
$route = $pos === false ? '/' : substr($uri, $pos + 4);
$route = trim($route, '/');
$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';

// CORS (same-origin primary; allow localhost for dev)
$origin = $_SERVER['HTTP_ORIGIN'] ?? '';
$allowed = [$origin];
header('Access-Control-Allow-Origin: ' . ($origin !== '' ? $origin : '*'));
header('Vary: Origin');
header('Access-Control-Allow-Headers: Content-Type, Authorization, X-Ingest-Secret');
header('Access-Control-Allow-Methods: GET, POST, PATCH, PUT, DELETE, OPTIONS');
if ($method === 'OPTIONS') {
    http_response_code(204);
    exit;
}

// ---- public endpoints ----

if ($route === 'health' || $route === '') {
    json_out(['status' => 'ok', 'service' => 'quarry-php-sqlite-api']);
}

if ($route === 'auth/config' && $method === 'GET') {
    json_out(['google_client_id' => setting_get('google_client_id')]);
}

if ($route === 'install/status' && $method === 'GET') {
    $count = (int)db()->query('SELECT COUNT(*) c FROM users')->fetch()['c'];
    json_out(['setup_required' => $count === 0]);
}

if ($route === 'install' && $method === 'POST') {
    $count = (int)db()->query('SELECT COUNT(*) c FROM users')->fetch()['c'];
    if ($count > 0) {
        json_out(['error' => 'Setup already completed.'], 403);
    }
    $b = request_body();
    $username = strtolower(preg_replace('/[^a-z0-9_.-]+/', '_', trim((string)($b['username'] ?? ''))));
    $password = (string)($b['password'] ?? '');
    $email = strtolower(trim((string)($b['email'] ?? '')));
    $fullName = trim((string)($b['full_name'] ?? $username));
    if ($username === '' || strlen($password) < 8) {
        json_out(['error' => 'Username and a password of at least 8 characters are required.'], 400);
    }
    $now = gmdate('c');
    $stmt = db()->prepare(
        'INSERT INTO users (username, full_name, email, password_hash, role, status, permissions, max_records, can_paginate, per_page, created_at, updated_at)
         VALUES (?, ?, ?, ?, "admin", "active", ?, NULL, 1, 50, ?, ?)'
    );
    $stmt->execute([$username, $fullName, $email, password_hash($password, PASSWORD_DEFAULT), '{}', $now, $now]);
    $user = sanitize_user(user_row($username));
    json_out(['ok' => true, 'user' => $user, 'token' => create_auth_token($username)], 201);
}

if ($route === 'auth/google' && $method === 'POST') {
    $b = request_body();
    $credential = trim((string)($b['credential'] ?? ''));
    if ($credential === '') {
        json_out(['error' => 'Google credential is required.'], 400);
    }
    $ctx = stream_context_create(['http' => ['timeout' => 8]]);
    $resp = @file_get_contents('https://oauth2.googleapis.com/tokeninfo?id_token=' . urlencode($credential), false, $ctx);
    $info = $resp ? json_decode($resp, true) : null;
    if (!is_array($info) || isset($info['error'])) {
        json_out(['error' => 'Google token verification failed.'], 401);
    }
    $cid = setting_get('google_client_id');
    if ($cid !== '' && ($info['aud'] ?? '') !== $cid) {
        json_out(['error' => 'Google token audience mismatch.'], 401);
    }
    if (strtolower((string)($info['email_verified'] ?? '')) !== 'true') {
        json_out(['error' => 'Google email is not verified.'], 401);
    }
    $email = strtolower(trim((string)($info['email'] ?? '')));
    $row = user_by_email($email);
    if (!$row || $row['status'] !== 'active') {
        json_out(['error' => 'You are not added. Please contact an administrator.'], 403);
    }
    json_out(['user' => sanitize_user($row), 'token' => create_auth_token($row['username'])]);
}

if ($route === 'login' && $method === 'POST') {
    $b = request_body();
    $uname = strtolower(trim((string)($b['username'] ?? '')));
    $password = (string)($b['password'] ?? '');
    $row = null;
    if (str_contains($uname, '@')) {
        $row = user_by_email($uname);
    } else {
        $row = user_row($uname);
    }
    if (!$row || $row['password_hash'] === '' || !password_verify($password, $row['password_hash'])) {
        json_out(['error' => 'Invalid credentials or use Google Sign-In.'], 401);
    }
    if ($row['role'] !== 'admin') {
        json_out(['error' => 'Password sign-in is only available for admin. Please use Google Sign-In.'], 403);
    }
    if ($row['status'] !== 'active') {
        json_out(['error' => 'Your account is currently disabled.'], 403);
    }
    json_out(['user' => sanitize_user($row), 'token' => create_auth_token($row['username'])]);
}

if ($route === 'logout' && $method === 'POST') {
    json_out(['ok' => true]);
}

// ---- ingest (called by GitHub Actions workflow) ----

if ($route === 'ingest' && $method === 'POST') {
    $secret = (string)($_SERVER['HTTP_X_INGEST_SECRET'] ?? '');
    $expected = setting_get('ingest_secret');
    if ($expected === '' || $secret === '' || !hash_equals($expected, $secret)) {
        json_out(['error' => 'Forbidden'], 403);
    }
    $payload = request_body();
    $incoming = $payload['records'] ?? [];
    $batches = $payload['batches'] ?? [];
    if (!is_array($incoming)) {
        json_out(['error' => 'Invalid payload.'], 400);
    }
    $pdo = db();
    $insRec = $pdo->prepare(
        'INSERT OR IGNORE INTO records (dedup_key, data, batch_id, scraped_by, scraped_at, search_query, business_name, location, website, has_social, has_phone, has_email)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)'
    );
    $insBatch = $pdo->prepare(
        'INSERT OR IGNORE INTO batches (id, query, created_by, created_at, cnt) VALUES (?, ?, ?, ?, ?)'
    );
    $added = 0;
    foreach ($incoming as $rec) {
        if (!is_array($rec)) {
            continue;
        }
        $key = dedup_key($rec);
        if ($key === '') {
            $key = 'r_' . bin2hex(random_bytes(8));
        }
        $insRec->execute([
            $key,
            json_encode($rec, JSON_UNESCAPED_UNICODE),
            (string)($rec['Batch ID'] ?? ''),
            (string)($rec['Scraped By'] ?? 'unknown'),
            (string)($rec['Scraped At'] ?? ''),
            (string)($rec['Search Query'] ?? ''),
            (string)($rec['Business Name'] ?? ''),
            (string)($rec['Location'] ?? ''),
            (string)($rec['Website'] ?? ''),
            !empty($rec['Has Social']) ? 1 : 0,
            (($rec['Phone Number'] ?? 'Not Found') !== 'Not Found') ? 1 : 0,
            (($rec['Public Email'] ?? 'Not Found') !== 'Not Found') ? 1 : 0,
        ]);
        $added += $insRec->rowCount();
    }
    foreach ((array)$batches as $b) {
        if (!is_array($b) || empty($b['id'])) {
            continue;
        }
        $insBatch->execute([
            (string)$b['id'],
            (string)($b['query'] ?? ''),
            (string)($b['created_by'] ?? ''),
            (string)($b['created_at'] ?? ''),
            (int)($b['count'] ?? 0),
        ]);
    }
    $total = (int)db()->query('SELECT COUNT(*) c FROM records')->fetch()['c'];
    json_out(['ok' => true, 'added' => $added, 'total_stored' => $total]);
}

// ---- scrape progress ingest (called by GitHub Actions workflow) ----

if (preg_match('#^scrape/progress/([A-Za-z0-9_]+)$#', $route, $m) && $method === 'POST') {
    $secret = (string)($_SERVER['HTTP_X_INGEST_SECRET'] ?? '');
    $expected = setting_get('ingest_secret');
    if ($expected === '' || $secret === '' || !hash_equals($expected, $secret)) {
        json_out(['error' => 'Forbidden'], 403);
    }
    $jobId = $m[1];
    $b = request_body();
    $prog = max(0, min(100, (int)($b['progress'] ?? 0)));
    $msg = substr(trim((string)($b['message'] ?? '')), 0, 300);
    $stmt = db()->prepare('UPDATE jobs SET progress = ?, message = ? WHERE id = ?');
    $stmt->execute([$prog, $msg, $jobId]);
    json_out(['ok' => $stmt->rowCount() > 0]);
}

// ---- authenticated endpoints ----

$user = null;
$publicRoutes = ['health', '', 'auth/config', 'install/status', 'install', 'auth/google', 'login', 'logout', 'ingest'];
$isPublic = in_array($route, $publicRoutes, true)
    || str_starts_with($route, 'ingest')
    || str_starts_with($route, 'scrape/progress/');
if (!$isPublic) {
    $user = require_login();
}

if ($route === 'me' && $method === 'GET') {
    json_out(['user' => $user]);
}

// ---- records ----

if ($route === 'records' && $method === 'GET') {
    require_perm($user, 'view_records');
    $opts = [
        'search' => $_GET['search'] ?? '',
        'only_social' => ($_GET['only_social'] ?? '') === 'true',
        'only_contact' => ($_GET['only_contact'] ?? '') === 'true',
        'batch_id' => $_GET['batch_id'] ?? '',
    ];
    [$pSql, $pArgs] = records_permitted_where($user);
    [$fConds, $fArgs] = records_filter_clauses($opts);
    $fWhere = $pSql . ($fConds ? ' AND ' . implode(' AND ', $fConds) : '');
    $fAllArgs = array_merge($pArgs, $fArgs);

    $uname = strtolower((string)$user['username']);
    $totalStored = count_where('lower(scraped_by) = ?', [$uname]);
    $totalPermitted = count_where($pSql, $pArgs);
    $totalFiltered = count_where($fWhere, $fAllArgs);
    $maxRec = $user['max_records'];

    $perPage = max(10, min(200, (int)($user['per_page'] ?: 50)));
    $canPaginate = (bool)$user['can_paginate'];
    if (!$canPaginate) {
        $pageItems = [];
        $stmt = db()->prepare('SELECT data FROM records WHERE ' . $fWhere . ' ORDER BY id DESC LIMIT ?');
        $stmt->execute(array_merge($fAllArgs, [$perPage]));
        foreach ($stmt->fetchAll() as $r) {
            $pageItems[] = json_decode($r['data'], true) ?: [];
        }
        $currentPage = 1;
        $totalPages = 1;
    } else {
        $totalPages = max(1, (int)ceil($totalFiltered / $perPage));
        $currentPage = max(1, min((int)($_GET['page'] ?? 1), $totalPages));
        $offset = ($currentPage - 1) * $perPage;
        $pageItems = [];
        $stmt = db()->prepare('SELECT data FROM records WHERE ' . $fWhere . ' ORDER BY id DESC LIMIT ? OFFSET ?');
        $stmt->execute(array_merge($fAllArgs, [$perPage, $offset]));
        foreach ($stmt->fetchAll() as $r) {
            $pageItems[] = json_decode($r['data'], true) ?: [];
        }
    }
    $withSocial = count_where($pSql . ' AND has_social = 1', $pArgs);
    $withPhone = count_where($pSql . ' AND has_phone = 1', $pArgs);
    $withEmail = count_where($pSql . ' AND has_email = 1', $pArgs);
    $batches = ($maxRec === null) ? user_batches($user) : [];
    json_out([
        'user' => $user,
        'records' => $pageItems,
        'pagination' => [
            'page' => $currentPage,
            'per_page' => $perPage,
            'total_pages' => $totalPages,
            'total_filtered' => $totalFiltered,
            'total_permitted' => $totalPermitted,
            'total_stored' => $totalStored,
            'max_records' => $maxRec,
            'can_paginate' => $canPaginate,
            'is_capped' => ($maxRec !== null && $totalStored > $maxRec) || (!$canPaginate && $totalFiltered > $perPage),
        ],
        'metrics' => [
            'permitted_count' => $totalPermitted,
            'with_social' => $withSocial,
            'with_phone' => $withPhone,
            'with_email' => $withEmail,
            'total_stored' => $totalStored,
        ],
        'batches' => $batches,
    ]);
}

if ($route === 'records/export' && $method === 'GET') {
    require_perm($user, 'export_csv');
    [$pSql, $pArgs] = records_permitted_where($user);
    [$fConds, $fArgs] = records_filter_clauses([
        'search' => $_GET['search'] ?? '',
        'only_social' => ($_GET['only_social'] ?? '') === 'true',
        'only_contact' => ($_GET['only_contact'] ?? '') === 'true',
        'batch_id' => $_GET['batch_id'] ?? '',
    ]);
    $fWhere = $pSql . ($fConds ? ' AND ' . implode(' AND ', $fConds) : '');
    $fAllArgs = array_merge($pArgs, $fArgs);

    $limitSql = '';
    $limitArgs = [];
    if (!$user['can_paginate']) {
        $limitSql = ' LIMIT ?';
        $limitArgs = [max(10, min(200, (int)($user['per_page'] ?: 50)))];
    }
    $stmt = db()->prepare('SELECT data FROM records WHERE ' . $fWhere . ' ORDER BY id DESC' . $limitSql);
    $stmt->execute(array_merge($fAllArgs, $limitArgs));
    $filtered = array_map(fn($r) => json_decode($r['data'], true) ?: [], $stmt->fetchAll());
    header('Content-Type: text/csv; charset=utf-8');
    header('Content-Disposition: attachment; filename=quarry_records.csv');
    echo records_csv($filtered);
    exit;
}

// ---- scrape ----

if ($route === 'scrape/start' && $method === 'POST') {
    require_perm($user, 'run_scraper');
    $b = request_body();
    $query = trim((string)($b['query'] ?? ''));
    if ($query === '') {
        json_out(['error' => 'Please enter a business search query.'], 400);
    }
    // 0 = unlimited — scraper enriches every discovered candidate.
    $maxLeads = max(0, (int)($b['max_leads'] ?? 0));
    $requireSocial = !empty($b['require_social']);
    $requireContact = !empty($b['require_contact']);

    if (setting_get('github_token') === '') {
        json_out(['error' => 'Search runner is not configured yet. Ask an administrator to configure it in Settings.'], 400);
    }

    $jobId = 'job_' . bin2hex(random_bytes(8));
    $res = gh_request('POST', '/actions/workflows/run-scraper.yml/dispatches', [
        'ref' => setting_get('github_branch', 'main') ?: 'main',
        'inputs' => [
            'query' => $query,
            'max_leads' => (string)$maxLeads,
            'require_social' => $requireSocial ? 'true' : 'false',
            'require_contact' => $requireContact ? 'true' : 'false',
            'user' => (string)$user['username'],
            'job_id' => $jobId,
        ],
    ]);
    if ($res['code'] < 200 || $res['code'] >= 300) {
        json_out(['error' => 'Search trigger failed (HTTP ' . $res['code'] . ').'], 502);
    }

    db()->prepare('INSERT INTO jobs (id, username, query, status, created_at) VALUES (?, ?, ?, "running", ?)')
        ->execute([$jobId, $user['username'], $query, time()]);
    json_out(['job_id' => $jobId], 202);
}

if (preg_match('#^scrape/status/([A-Za-z0-9_]+)$#', $route, $m) && $method === 'GET') {
    $jobId = $m[1];
    $stmt = db()->prepare('SELECT * FROM jobs WHERE id = ?');
    $stmt->execute([$jobId]);
    $job = $stmt->fetch();
    if (!$job) {
        json_out(['error' => 'Job not found.'], 404);
    }
    $storedProg = (int)($job['progress'] ?? 0);
    $storedMsg = (string)($job['message'] ?? '');
    // Prefer live progress reported by the scraper itself when available
    $live = function (int $fallbackProg, string $fallbackMsg) use ($storedProg, $storedMsg): array {
        return [
            'status' => 'running',
            'progress' => $storedProg > 0 ? $storedProg : $fallbackProg,
            'message' => $storedMsg !== '' ? $storedMsg : $fallbackMsg,
        ];
    };
    $runs = gh_runs_cached();
    if ($runs === null) {
        json_out($live(22, 'Search job queued...'));
    }
    $run = null;
    foreach ($runs as $r) {
        if (strtotime($r['created_at'] ?? '') >= ((int)$job['created_at'] - 20)) {
            $run = $r;
            break;
        }
    }
    if (!$run) {
        json_out($live(12, 'Starting search job...'));
    }
    $status = $run['status'] ?? '';
    if (in_array($status, ['queued', 'waiting', 'pending', 'requested'], true)) {
        json_out($live(22, 'Search job queued...'));
    }
    if ($status !== 'completed') {
        json_out($live(60, 'Discovering and enriching business leads...'));
    }
    $conclusion = $run['conclusion'] ?? '';
    if ($conclusion !== 'success') {
        json_out(['status' => 'failed', 'progress' => 100, 'message' => 'Search failed (' . $conclusion . ').']);
    }
    db()->prepare('UPDATE jobs SET status = "completed" WHERE id = ?')->execute([$jobId]);
    json_out(['status' => 'completed', 'progress' => 100, 'message' => 'Search complete! Records updated.']);
}

// ---- admin: users ----

if ($route === 'admin/users' && $method === 'GET') {
    require_perm($user, 'manage_users');
    json_out(['users' => list_users()]);
}

if ($route === 'admin/users' && $method === 'POST') {
    require_perm($user, 'manage_users');
    $b = request_body();
    $email = strtolower(trim((string)($b['email'] ?? '')));
    if ($email === '' || !filter_var($email, FILTER_VALIDATE_EMAIL)) {
        json_out(['error' => 'Please provide a valid Google email address.'], 400);
    }
    if (user_by_email($email)) {
        json_out(['error' => "Email '$email' is already added."], 400);
    }
    $uname = preg_replace('/[^a-z0-9_.-]+/', '_', strstr($email, '@', true) ?: 'user');
    $uname = trim($uname, '_') ?: 'user';
    $uname = substr($uname, 0, 28);
    if (user_row($uname)) {
        $uname = substr($uname, 0, 25) . '_' . bin2hex(random_bytes(1));
    }
    $reqRole = (string)($b['role'] ?? 'user');
    $role = in_array($reqRole, ['admin', 'manager', 'user', 'viewer'], true) ? $reqRole : 'user';
    $rawPerms = isset($b['permissions']) && is_array($b['permissions']) ? $b['permissions'] : null;
    $perms = normalize_permissions($role, $rawPerms);
    $maxRec = null;
    if (array_key_exists('max_records', $b) && $b['max_records'] !== null && $b['max_records'] !== '') {
        $maxRec = max(1, (int)$b['max_records']);
    }
    $perPage = max(10, min(200, (int)($b['per_page'] ?? 50)));
    $now = gmdate('c');
    db()->prepare(
        'INSERT INTO users (username, full_name, email, password_hash, role, status, permissions, max_records, can_paginate, per_page, created_at, updated_at)
         VALUES (?, ?, ?, "", ?, ?, ?, ?, ?, ?, ?, ?)'
    )->execute([
        $uname,
        substr(trim((string)($b['full_name'] ?? $uname)), 0, 80) ?: $uname,
        $email,
        $role,
        ($b['status'] ?? '') === 'disabled' ? 'disabled' : 'active',
        json_encode($perms),
        $maxRec,
        !empty($b['can_paginate']) ? 1 : 0,
        $perPage,
        $now,
        $now,
    ]);
    json_out(['user' => sanitize_user(user_row($uname))], 201);
}

if (preg_match('#^admin/users/([A-Za-z0-9_.\-]+)$#', $route, $m)) {
    $target = strtolower($m[1]);
    if ($method === 'PATCH' || $method === 'PUT') {
        require_perm($user, 'manage_users');
        $row = user_row($target);
        if (!$row) {
            json_out(['error' => 'User not found.'], 404);
        }
        $b = request_body();
        if (isset($b['full_name'])) {
            db()->prepare('UPDATE users SET full_name = ? WHERE username = ?')
                ->execute([substr(trim((string)$b['full_name']), 0, 80) ?: $target, $target]);
            $row = user_row($target);
        }
        if (isset($b['email'])) {
            $newEmail = strtolower(trim((string)$b['email']));
            if ($newEmail !== '' && user_by_email($newEmail) && strtolower(user_by_email($newEmail)['username']) !== $target) {
                json_out(['error' => "Email '$newEmail' is already assigned to another user."], 400);
            }
            db()->prepare('UPDATE users SET email = ? WHERE username = ?')->execute([$newEmail, $target]);
            $row = user_row($target);
        }
        $role = $row['role'];
        if (!empty($b['role']) && in_array((string)$b['role'], ['admin', 'manager', 'user', 'viewer'], true)) {
            if ($target === $user['username'] && $b['role'] !== 'admin') {
                json_out(['error' => 'You cannot remove your own admin role.'], 400);
            }
            $role = (string)$b['role'];
            db()->prepare('UPDATE users SET role = ? WHERE username = ?')->execute([$role, $target]);
            $row = user_row($target);
        }
        if (isset($b['permissions']) && is_array($b['permissions'])) {
            $perms = normalize_permissions($role, $b['permissions']);
        } elseif (isset($b['role'])) {
            $perms = normalize_permissions($role, null);
        } else {
            $perms = null;
        }
        if ($perms !== null) {
            db()->prepare('UPDATE users SET permissions = ? WHERE username = ?')->execute([json_encode($perms), $target]);
        }
        if (isset($b['status']) && in_array($b['status'], ['active', 'disabled'], true)) {
            if ($target === $user['username'] && $b['status'] !== 'active') {
                json_out(['error' => 'You cannot disable your own account.'], 400);
            }
            db()->prepare('UPDATE users SET status = ? WHERE username = ?')->execute([$b['status'], $target]);
        }
        if (array_key_exists('max_records', $b)) {
            $mr = ($b['max_records'] === null || $b['max_records'] === '') ? null : max(1, (int)$b['max_records']);
            db()->prepare('UPDATE users SET max_records = ? WHERE username = ?')->execute([$mr, $target]);
        }
        if (array_key_exists('can_paginate', $b)) {
            db()->prepare('UPDATE users SET can_paginate = ? WHERE username = ?')->execute([!empty($b['can_paginate']) ? 1 : 0, $target]);
        }
        if (array_key_exists('per_page', $b)) {
            db()->prepare('UPDATE users SET per_page = ? WHERE username = ?')->execute([max(10, min(200, (int)$b['per_page'])), $target]);
        }
        db()->prepare('UPDATE users SET updated_at = ? WHERE username = ?')->execute([gmdate('c'), $target]);
        json_out(['user' => sanitize_user(user_row($target))]);
    }
    if ($method === 'DELETE') {
        require_perm($user, 'manage_users');
        if ($target === $user['username']) {
            json_out(['error' => 'You cannot delete your own active account.'], 400);
        }
        if (!user_row($target)) {
            json_out(['error' => 'User not found.'], 404);
        }
        db()->prepare('DELETE FROM users WHERE username = ?')->execute([$target]);
        json_out(['ok' => true]);
    }
}

// ---- admin: settings / storage / clear ----

if ($route === 'admin/storage' && $method === 'GET') {
    require_perm($user, 'manage_settings');
    $uc = (int)db()->query('SELECT COUNT(*) c FROM users')->fetch()['c'];
    $rc = (int)db()->query('SELECT COUNT(*) c FROM records')->fetch()['c'];
    json_out(['user_count' => $uc, 'record_count' => $rc]);
}

if ($route === 'admin/records/clear' && $method === 'POST') {
    require_perm($user, 'manage_settings');
    // Every user can only clear their own records — data stays isolated per user.
    db()->prepare('DELETE FROM records WHERE lower(scraped_by) = ?')->execute([strtolower((string)$user['username'])]);
    db()->prepare('DELETE FROM batches WHERE lower(created_by) = ?')->execute([strtolower((string)$user['username'])]);
    json_out(['ok' => true]);
}

if ($route === 'admin/settings') {
    if ($method === 'GET') {
        require_perm($user, 'manage_settings');
        json_out([
            'google_client_id' => setting_get('google_client_id'),
            'gsheet_webhook' => setting_get('gsheet_webhook'),
            'google_maps_api_key_set' => setting_get('google_maps_api_key') !== '',
            'github_token_set' => setting_get('github_token') !== '',
            'github_repo' => setting_get('github_repo', 'UmairYousafzia/portal'),
            'github_branch' => setting_get('github_branch', 'main'),
            'ingest_secret' => setting_get('ingest_secret'),
        ]);
    }
    if ($method === 'POST') {
        require_perm($user, 'manage_settings');
        $b = request_body();
        foreach (['google_client_id', 'gsheet_webhook', 'google_maps_api_key', 'github_repo', 'github_branch', 'ingest_secret'] as $k) {
            if (array_key_exists($k, $b)) {
                setting_set($k, trim((string)$b[$k]));
            }
        }
        if (array_key_exists('github_token', $b)) {
            setting_set('github_token', trim((string)$b['github_token']));
        }
        json_out([
            'ok' => true,
            'google_client_id' => setting_get('google_client_id'),
            'gsheet_webhook' => setting_get('gsheet_webhook'),
            'google_maps_api_key_set' => setting_get('google_maps_api_key') !== '',
            'github_token_set' => setting_get('github_token') !== '',
            'github_repo' => setting_get('github_repo', 'UmairYousafzia/portal'),
            'github_branch' => setting_get('github_branch', 'main'),
            'ingest_secret' => setting_get('ingest_secret'),
        ]);
    }
}

json_out(['error' => 'Not found.'], 404);
