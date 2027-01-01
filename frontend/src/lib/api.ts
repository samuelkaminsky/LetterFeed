import { toast } from "sonner";

const API_BASE_URL = '/api';

export type FeedFormat = "atom" | "rss" | "json";

export interface Sender {
    id: string;
    email: string;
    newsletter_id: string;
}

export interface Entry {
    id: string;
    newsletter_id: string;
    subject: string;
    body: string;
    message_id: string;
    received_at: string;
    url?: string | null;
}

export interface SyncRun {
    id?: number | null;
    started_at: string;
    finished_at: string | null;
    status: "success" | "error";
    emails_processed: number;
    error: string | null;
}

export interface SyncStatus {
    is_running: boolean;
    last_run_at: string | null;
    last_success_at: string | null;
    last_status: "idle" | "running" | "success" | "error";
    last_error: string | null;
    last_emails_processed: number;
    next_run_at: string | null;
    consecutive_failures?: number;
    imap_idle_active?: boolean;
    recent_runs?: SyncRun[];
}

export interface BackfillResponse {
    checked: number;
    ingested: number;
    skipped_existing: number;
}

export interface ReprocessResponse {
    checked: number;
    updated: number;
    ingested: number;
    folders_scanned: string[];
}

export interface EntrySearchResult {
    id: string;
    newsletter_id: string;
    newsletter_name: string;
    subject: string;
    snippet: string;
    body: string;
    received_at: string;
    url?: string | null;
}

export interface EntrySearchResponse {
    query: string;
    total: number;
    limit: number;
    offset: number;
    results: EntrySearchResult[];
}

export type NewsletterJobKind = "backfill" | "reprocess";
export type NewsletterJobState = "running" | "completed" | "failed";

export interface NewsletterJobStatus {
    job_id: string;
    kind: NewsletterJobKind;
    newsletter_id: string;
    status: NewsletterJobState;
    checked: number;
    updated: number;
    ingested: number;
    skipped_existing: number;
    folders_scanned: string[];
    current_folder: string | null;
    error: string | null;
    started_at: string;
    finished_at: string | null;
}

export interface PreviewExtractOptions {
    stripAfterText?: string | null;
    stripBeforeText?: string | null;
}

export interface PreviewExtractResponse {
    raw_sanitized: string;
    extracted: string;
}

export interface DiscoveredSender {
    email: string;
    name: string;
    count: number;
    latest_subject: string;
    latest_date: string | null;
    list_id: string | null;
    has_unsubscribe: boolean;
}

export interface DiscoverSendersResponse {
    folder: string;
    scanned_messages: number;
    candidates: DiscoveredSender[];
}

export interface DatabaseStats {
    database_size_bytes: number | null;
    total_newsletters: number;
    active_newsletters: number;
    paused_newsletters: number;
    total_entries: number;
    oldest_entry_at: string | null;
    newest_entry_at: string | null;
    feed_retention_days: number | null;
}

export interface NewsletterConfigItem {
    name: string;
    slug?: string | null;
    is_active?: boolean;
    sender_emails: string[];
    search_folder?: string | null;
    move_to_folder?: string | null;
    mark_as_read?: boolean | null;
    keep_in_folder?: boolean;
    extract_content?: boolean;
    tags?: string[];
    subject_filter?: string | null;
    list_id_filter?: string | null;
    icon_url?: string | null;
    strip_before_text?: string | null;
    strip_after_text?: string | null;
    subject_strip_prefix?: string | null;
}

export interface NewsletterExportPayload {
    version: number;
    exported_at: string;
    newsletters: NewsletterConfigItem[];
}

export interface NewsletterImportResponse {
    created: number;
    skipped: number;
    errors: string[];
}

export interface ReextractResponse {
    processed: number;
    updated: number;
    failed: number;
}

export interface Newsletter {
  id: string
  name: string
  slug: string | null
  is_active: boolean
  search_folder?: string | null
  move_to_folder?: string | null
  mark_as_read?: boolean | null
  keep_in_folder?: boolean
  extract_content: boolean
  senders: { id: string; email: string }[]
  entries_count: number
  tags?: string[]
  subject_filter?: string | null
  list_id_filter?: string | null
  icon_url?: string | null
  strip_before_text?: string | null
  strip_after_text?: string | null
  subject_strip_prefix?: string | null
  unsubscribe_url?: string | null
  last_received_at?: string | null
}

export interface NewsletterCreate {
    name: string;
    slug?: string | null;
    is_active?: boolean;
    sender_emails: string[];
    search_folder?: string | null;
    move_to_folder?: string | null;
    mark_as_read?: boolean | null;
    keep_in_folder?: boolean;
    extract_content: boolean;
    tags?: string[];
    subject_filter?: string | null;
    list_id_filter?: string | null;
    icon_url?: string | null;
    strip_before_text?: string | null;
    strip_after_text?: string | null;
    subject_strip_prefix?: string | null;
}

export interface NewsletterUpdate {
    name: string;
    slug?: string | null;
    is_active?: boolean;
    sender_emails: string[];
    search_folder?: string | null;
    move_to_folder?: string | null;
    mark_as_read?: boolean | null;
    keep_in_folder?: boolean;
    extract_content: boolean;
    tags?: string[];
    subject_filter?: string | null;
    list_id_filter?: string | null;
    icon_url?: string | null;
    strip_before_text?: string | null;
    strip_after_text?: string | null;
    subject_strip_prefix?: string | null;
}

export interface Settings {
    id: number;
    imap_server: string;
    imap_port?: number;
    imap_use_starttls?: boolean;
    imap_idle_enabled?: boolean;
    imap_username: string;
    search_folder: string;
    move_to_folder?: string | null;
    mark_as_read: boolean;
    email_check_interval: number;
    auto_add_new_senders: boolean;
    auth_username?: string | null;
    auth_password?: string | null;
    locked_fields: string[];
    master_feed_token?: string | null;
}

export interface SettingsCreate {
    imap_server: string;
    imap_port?: number;
    imap_use_starttls?: boolean;
    imap_idle_enabled?: boolean;
    imap_username: string;
    imap_password?: string | null;
    search_folder: string;
    move_to_folder?: string | null;
    mark_as_read: boolean;
    email_check_interval: number;
    auto_add_new_senders: boolean;
    auth_username?: string | null;
    auth_password?: string | null;
}

export interface AuthStatusResponse {
    auth_enabled: boolean;
    authenticated?: boolean;
    passkeys_enabled?: boolean;
}

export interface PasskeySummary {
    id: string;
    name: string;
    provider_name?: string | null;
    aaguid: string;
    device_type: string;
    backed_up: boolean;
    transports: string[];
    created_at: string;
    last_used_at?: string | null;
}

export interface PasskeyListResponse {
    rp_id: string;
    user_id: string;
    username?: string | null;
    passkeys: PasskeySummary[];
}

export interface PasskeyOptionsResponse {
    challenge_id: string;
    options: Record<string, unknown>;
}

export function getHttpStatus(error: unknown): number | null {
    if (
        error &&
        typeof error === "object" &&
        "status" in error &&
        typeof error.status === "number"
    ) {
        return error.status;
    }
    return null;
}

interface FetcherConfig {
    returnEmptyArrayOnFailure?: boolean;
    suppressToast?: boolean;
}

const AUTH_EXEMPT_PATHS = [
    "/auth/login",
    "/auth/status",
    "/auth/verify",
    "/auth/passkeys/login/options",
    "/auth/passkeys/login/verify",
];

let unauthorizedHandler: (() => void) | null = null;
let handlingUnauthorized = false;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
    unauthorizedHandler = handler;
    handlingUnauthorized = false;
}

function isAuthExemptUrl(url: string): boolean {
    return AUTH_EXEMPT_PATHS.some((path) => {
        const fullPath = `${API_BASE_URL}${path}`;
        return url === fullPath || url.startsWith(`${fullPath}?`);
    });
}

function isLoginUrl(url: string): boolean {
    return ["/auth/login", "/auth/passkeys/login/verify"].some((path) => {
        const fullPath = `${API_BASE_URL}${path}`;
        return url === fullPath || url.startsWith(`${fullPath}?`);
    });
}

function appendFormatParam(url: string, format: FeedFormat = "atom"): string {
    if (format === "atom") {
        return url;
    }
    const separator = url.includes("?") ? "&" : "?";
    return `${url}${separator}format=${format}`;
}

function extractErrorDetail(errorData: unknown): string | null {
    if (!errorData || typeof errorData !== "object" || !("detail" in errorData)) {
        return null;
    }
    const { detail } = errorData;
    if (typeof detail === "string" && detail.trim()) {
        return detail;
    }
    if (Array.isArray(detail)) {
        const messages = detail
            .map((item: unknown) => {
                if (typeof item === "string" && item.trim()) {
                    return item;
                }
                if (item && typeof item === "object" && "msg" in item && typeof item.msg === "string") {
                    return item.msg;
                }
                return null;
            })
            .filter((msg): msg is string => Boolean(msg));
        if (messages.length > 0) {
            return messages.join("; ");
        }
    }
    return null;
}

async function fetcher<T>(
    url: string,
    options: RequestInit = {},
    errorMessagePrefix: string,
    config: FetcherConfig = {}
): Promise<T> {
    const { returnEmptyArrayOnFailure = false, suppressToast = false } = config;
    try {
        // Enforce same-origin credentials without mutating caller's options
        const fetchOptions: RequestInit = {
            ...options,
            credentials: 'same-origin',
        };

        const response = await fetch(url, fetchOptions);
        if (!response.ok) {
            const statusFallback =
                response.status === 504 || response.status === 524
                    ? `Request timed out (HTTP ${response.status})`
                    : response.statusText || `HTTP ${response.status}`;
            let errorText = `${errorMessagePrefix}: ${statusFallback}`;
            try {
                const errorData: unknown = await response.json();
                const detail = extractErrorDetail(errorData);
                if (detail) {
                    errorText = detail;
                }
            } catch {
                // ignore error if response is not JSON
            }

            if (response.status === 401 && !isAuthExemptUrl(url) && unauthorizedHandler) {
                const isFirstUnauthorized = !handlingUnauthorized;
                if (isFirstUnauthorized) {
                    handlingUnauthorized = true;
                    unauthorizedHandler();
                    if (!suppressToast) {
                        toast.error("Session expired. Please log in again.");
                    }
                }
                const error = new Error(errorText);
                Object.assign(error, { toasted: true, status: response.status });
                throw error;
            }

            if (!suppressToast) {
                toast.error(errorText);
            }
            if (returnEmptyArrayOnFailure) {
                return [] as T;
            }
            const error = new Error(errorText);
            Object.assign(error, { status: response.status });
            if (!suppressToast) {
                Object.assign(error, { toasted: true });
            }
            throw error;
        }
        if (isLoginUrl(url)) {
            handlingUnauthorized = false;
        }
        // For login or delete, we might not have a body
        if (response.status === 204) {
            return {} as T;
        }
        return response.json();
    } catch (error) {
        if (error instanceof TypeError && !suppressToast) {
            toast.error("Network error: Could not connect to the backend.");
            Object.assign(error, { toasted: true });
        }
        if (returnEmptyArrayOnFailure) {
            return [] as T;
        }
        throw error;
    }
}

export async function getAuthStatus(): Promise<AuthStatusResponse> {
    return fetcher<AuthStatusResponse>(
        `${API_BASE_URL}/auth/status`,
        {},
        "Failed to fetch auth status"
    );
}

export async function login(
    username: string,
    password: string,
    rememberMe: boolean = false
): Promise<void> {
    const formData = new URLSearchParams();
    formData.append('username', username);
    formData.append('password', password);
    if (rememberMe) {
        formData.append('remember_me', 'true');
    }

    await fetcher<{ access_token: string }>(`${API_BASE_URL}/auth/login`, {
        method: 'POST',
        body: formData,
        headers: {
            'Content-Type': 'application/x-www-form-urlencoded',
        },
    }, "Login failed");
}

export async function logout(): Promise<void> {
    await fetcher<void>(`${API_BASE_URL}/auth/logout`, {
        method: 'POST',
    }, "Logout failed");
}

export async function verifyAuth(): Promise<boolean> {
    try {
        const response = await fetch(`${API_BASE_URL}/auth/verify`, { credentials: 'same-origin' });
        return response.ok;
    } catch {
        return false;
    }
}

export async function getPasskeys(
    options: { suppressToast?: boolean } = {}
): Promise<PasskeyListResponse> {
    return fetcher<PasskeyListResponse>(
        `${API_BASE_URL}/auth/passkeys`,
        {},
        "Failed to fetch passkeys",
        options
    );
}

export async function getPasskeyRegistrationOptions(
    options: { suppressToast?: boolean } = {}
): Promise<PasskeyOptionsResponse> {
    return fetcher<PasskeyOptionsResponse>(
        `${API_BASE_URL}/auth/passkeys/register/options`,
        { method: "POST" },
        "Failed to start passkey registration",
        options
    );
}

export async function verifyPasskeyRegistration(
    challengeId: string,
    credential: Record<string, unknown>,
    name?: string,
    options: { suppressToast?: boolean } = {}
): Promise<PasskeySummary> {
    return fetcher<PasskeySummary>(
        `${API_BASE_URL}/auth/passkeys/register/verify`,
        {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                challenge_id: challengeId,
                credential,
                ...(name?.trim() ? { name: name.trim() } : {}),
            }),
        },
        "Failed to register passkey",
        options
    );
}

export async function renamePasskey(
    credentialId: string,
    name: string,
    options: { suppressToast?: boolean } = {}
): Promise<PasskeySummary> {
    return fetcher<PasskeySummary>(
        `${API_BASE_URL}/auth/passkeys/${encodeURIComponent(credentialId)}`,
        {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name }),
        },
        "Failed to rename passkey",
        options
    );
}

export async function deletePasskey(
    credentialId: string,
    options: { suppressToast?: boolean } = {}
): Promise<{ deleted: boolean }> {
    return fetcher<{ deleted: boolean }>(
        `${API_BASE_URL}/auth/passkeys/${encodeURIComponent(credentialId)}`,
        { method: "DELETE" },
        "Failed to delete passkey",
        options
    );
}

export async function getPasskeyLoginOptions(
    options: { suppressToast?: boolean } = {}
): Promise<PasskeyOptionsResponse> {
    return fetcher<PasskeyOptionsResponse>(
        `${API_BASE_URL}/auth/passkeys/login/options`,
        { method: "POST" },
        "Failed to start passkey sign-in",
        options
    );
}

export async function verifyPasskeyLogin(
    challengeId: string,
    credential: Record<string, unknown>,
    rememberMe: boolean = false,
    options: { suppressToast?: boolean } = {}
): Promise<void> {
    await fetcher<{ access_token: string }>(
        `${API_BASE_URL}/auth/passkeys/login/verify`,
        {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                challenge_id: challengeId,
                credential,
                remember_me: rememberMe,
            }),
        },
        "Passkey sign-in failed",
        options
    );
}

export async function getNewsletters(): Promise<Newsletter[]> {
    return fetcher<Newsletter[]>(`${API_BASE_URL}/newsletters`, {}, "Failed to fetch newsletters");
}

export async function createNewsletter(newsletter: NewsletterCreate): Promise<Newsletter> {
    return fetcher<Newsletter>(`${API_BASE_URL}/newsletters`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify(newsletter),
    }, "Failed to create newsletter");
}

export async function updateNewsletter(
    id: string,
    newsletter: NewsletterUpdate,
    options: { suppressToast?: boolean } = {}
): Promise<Newsletter> {
    return fetcher<Newsletter>(`${API_BASE_URL}/newsletters/${id}`, {
        method: 'PUT',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify(newsletter),
    }, "Failed to update newsletter", options);
}

export async function deleteNewsletter(
    id: string,
    options: { suppressToast?: boolean } = {}
): Promise<void> {
    await fetcher<void>(`${API_BASE_URL}/newsletters/${id}`, {
        method: 'DELETE',
    }, "Failed to delete newsletter", options);
}

export async function rotateNewsletterId(id: string): Promise<Newsletter> {
    return fetcher<Newsletter>(`${API_BASE_URL}/newsletters/${encodeURIComponent(id)}/rotate-id`, {
        method: 'POST',
    }, "Failed to rotate newsletter feed URL");
}

export async function backfillNewsletter(
    id: string,
    options: { days?: number; limit?: number } = {}
): Promise<BackfillResponse> {
    return fetcher<BackfillResponse>(
        `${API_BASE_URL}/newsletters/${encodeURIComponent(id)}/backfill`,
        {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify({
                days: options.days ?? 7,
                limit: options.limit ?? 10,
            }),
        },
        "Failed to backfill newsletter emails"
    );
}

export async function startAsyncBackfill(
    id: string,
    options: { days?: number; limit?: number } = {}
): Promise<NewsletterJobStatus> {
    return fetcher<NewsletterJobStatus>(
        `${API_BASE_URL}/newsletters/${encodeURIComponent(id)}/backfill/async`,
        {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify({
                days: options.days ?? 7,
                limit: options.limit ?? 10,
            }),
        },
        "Failed to start newsletter backfill"
    );
}

export async function reprocessNewsletter(
    id: string,
    options: { days?: number; limit?: number } = {}
): Promise<ReprocessResponse> {
    return fetcher<ReprocessResponse>(
        `${API_BASE_URL}/newsletters/${encodeURIComponent(id)}/reprocess`,
        {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify({
                days: options.days ?? 30,
                limit: options.limit ?? 25,
            }),
        },
        "Failed to reprocess newsletter feed"
    );
}

export async function startAsyncReprocess(
    id: string,
    options: { days?: number; limit?: number } = {}
): Promise<NewsletterJobStatus> {
    return fetcher<NewsletterJobStatus>(
        `${API_BASE_URL}/newsletters/${encodeURIComponent(id)}/reprocess/async`,
        {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify({
                days: options.days ?? 30,
                limit: options.limit ?? 25,
            }),
        },
        "Failed to start newsletter reprocess"
    );
}

export async function getNewsletterJob(jobId: string): Promise<NewsletterJobStatus> {
    return fetcher<NewsletterJobStatus>(
        `${API_BASE_URL}/newsletters/jobs/${encodeURIComponent(jobId)}`,
        {},
        "Failed to fetch job status",
        { suppressToast: true }
    );
}

export async function searchEntries(
    query: string,
    options: { newsletterId?: string | null; limit?: number; offset?: number } = {}
): Promise<EntrySearchResponse> {
    const params = new URLSearchParams();
    params.set("q", query.trim());
    if (options.newsletterId && options.newsletterId.trim()) {
        params.set("newsletter_id", options.newsletterId.trim());
    }
    if (options.limit !== undefined) {
        params.set("limit", String(options.limit));
    }
    if (options.offset !== undefined) {
        params.set("offset", String(options.offset));
    }
    return fetcher<EntrySearchResponse>(
        `${API_BASE_URL}/entries/search?${params.toString()}`,
        {},
        "Failed to search entries"
    );
}

export async function getNewsletterEntries(
    id: string,
    skip: number = 0,
    limit: number = 20
): Promise<Entry[]> {
    return fetcher<Entry[]>(
        `${API_BASE_URL}/newsletters/${encodeURIComponent(id)}/entries?skip=${skip}&limit=${limit}`,
        {},
        "Failed to fetch newsletter entries"
    );
}

export async function deleteNewsletterEntry(
    newsletterId: string,
    entryId: string
): Promise<{ deleted: boolean; id: string }> {
    return fetcher<{ deleted: boolean; id: string }>(
        `${API_BASE_URL}/newsletters/${encodeURIComponent(newsletterId)}/entries/${encodeURIComponent(entryId)}`,
        {
            method: 'DELETE',
        },
        "Failed to delete entry"
    );
}

export async function previewExtractHtml(
    html: string,
    options?: string | PreviewExtractOptions | null
): Promise<PreviewExtractResponse> {
    const stripAfterText =
        typeof options === "string" ? options : options?.stripAfterText;
    const stripBeforeText =
        typeof options === "string" ? undefined : options?.stripBeforeText;
    const trimmedStripAfter = stripAfterText?.trim();
    const trimmedStripBefore = stripBeforeText?.trim();
    const payload: {
        html: string;
        strip_after_text?: string;
        strip_before_text?: string;
    } = { html };
    if (trimmedStripAfter) {
        payload.strip_after_text = trimmedStripAfter;
    }
    if (trimmedStripBefore) {
        payload.strip_before_text = trimmedStripBefore;
    }
    return fetcher<PreviewExtractResponse>(`${API_BASE_URL}/newsletters/preview-extract`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify(payload),
    }, "Failed to preview content extraction");
}

export async function reextractNewsletterEntries(id: string): Promise<ReextractResponse> {
    return fetcher<ReextractResponse>(
        `${API_BASE_URL}/newsletters/${encodeURIComponent(id)}/reextract-entries`,
        {
            method: 'POST',
        },
        "Failed to re-extract newsletter entries"
    );
}

export async function exportNewsletterConfig(): Promise<NewsletterExportPayload> {
    return fetcher<NewsletterExportPayload>(
        `${API_BASE_URL}/newsletters/export`,
        {},
        "Failed to export newsletter configuration"
    );
}

export async function importNewsletterConfig(
    newsletters: NewsletterConfigItem[],
    skipExisting: boolean = true
): Promise<NewsletterImportResponse> {
    return fetcher<NewsletterImportResponse>(
        `${API_BASE_URL}/newsletters/import`,
        {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify({ newsletters, skip_existing: skipExisting }),
        },
        "Failed to import newsletter configuration"
    );
}

export async function getSettings(): Promise<Settings> {
    return fetcher<Settings>(`${API_BASE_URL}/imap/settings`, {}, "Failed to fetch settings");
}

export async function updateSettings(settings: SettingsCreate): Promise<Settings> {
    return fetcher<Settings>(`${API_BASE_URL}/imap/settings`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify(settings),
    }, "Failed to update settings");
}

export async function getImapFolders(): Promise<string[]> {
    return fetcher<string[]>(
        `${API_BASE_URL}/imap/folders`,
        {},
        "Failed to fetch IMAP folders",
        { returnEmptyArrayOnFailure: true }
    );
}

export async function discoverInboxSenders(
    options: { days?: number; folder?: string | null; limit?: number } = {}
): Promise<DiscoverSendersResponse> {
    const params = new URLSearchParams();
    params.set("days", String(options.days ?? 30));
    if (options.folder && options.folder.trim()) {
        params.set("folder", options.folder.trim());
    }
    params.set("limit", String(options.limit ?? 50));
    return fetcher<DiscoverSendersResponse>(
        `${API_BASE_URL}/imap/discover?${params.toString()}`,
        {},
        "Failed to discover senders"
    );
}

export async function getDatabaseStats(
    options: { suppressToast?: boolean } = {}
): Promise<DatabaseStats> {
    const { suppressToast = true } = options;
    return fetcher<DatabaseStats>(
        `${API_BASE_URL}/imap/stats`,
        {},
        "Failed to fetch database stats",
        { suppressToast }
    );
}

export async function testImapConnection(
    settings?: SettingsCreate,
    options: { suppressToast?: boolean } = {}
): Promise<{ message: string }> {
    const { suppressToast = true } = options;
    return fetcher<{ message: string }>(
        `${API_BASE_URL}/imap/test`,
        {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: settings ? JSON.stringify(settings) : undefined,
        },
        "Failed to test IMAP connection",
        { suppressToast }
    );
}

export async function processEmails(): Promise<{ message: string; status?: string }> {
    return fetcher<{ message: string; status?: string }>(`${API_BASE_URL}/imap/process`, {
        method: 'POST',
    }, "Failed to process emails");
}

export async function getSyncStatus(): Promise<SyncStatus> {
    return fetcher<SyncStatus>(
        `${API_BASE_URL}/imap/status`,
        {},
        "Failed to fetch sync status",
        { suppressToast: true }
    );
}

export async function rotateMasterFeedToken(): Promise<{ master_feed_token: string }> {
    return fetcher<{ master_feed_token: string }>(`${API_BASE_URL}/imap/master-feed-token/rotate`, {
        method: 'POST',
    }, "Failed to rotate master feed token");
}

export function getBackupDownloadUrl(): string {
    return `${API_BASE_URL}/imap/backup`;
}

export function getFeedUrl(
    newsletter: Newsletter,
    isAuthEnabled: boolean = true,
    format: FeedFormat = "atom"
): string {
    const baseUrl =
        !isAuthEnabled && newsletter.slug
            ? `${API_BASE_URL}/feeds/${newsletter.slug}`
            : `${API_BASE_URL}/feeds/${newsletter.id}`;
    return appendFormatParam(baseUrl, format);
}

export function getMasterFeedUrl(
    masterFeedToken?: string | null,
    format: FeedFormat = "atom"
): string {
    const baseUrl = masterFeedToken
        ? `${API_BASE_URL}/feeds/all?token=${masterFeedToken}`
        : `${API_BASE_URL}/feeds/all`;
    return appendFormatParam(baseUrl, format);
}

export function getTagFeedUrl(
    tag: string,
    masterFeedToken?: string | null,
    format: FeedFormat = "atom",
    isAuthEnabled: boolean = true
): string {
    const encodedTag = encodeURIComponent(tag);
    const baseUrl = isAuthEnabled && masterFeedToken
        ? `${API_BASE_URL}/feeds/tag/${encodedTag}?token=${encodeURIComponent(masterFeedToken)}`
        : `${API_BASE_URL}/feeds/tag/${encodedTag}`;
    return appendFormatParam(baseUrl, format);
}
