export type SourceKind = "nyaa" | "knaben" | "apibay" | "javdb" | "javbus" | "rss";

export type Source = {
  id: number;
  name: string;
  url: string;
  kind?: SourceKind;
  params?: Record<string, unknown>;
  enabled: boolean;
  default_category: string | null;
  last_run: number | null;
  last_count: number | null;
  last_error: string | null;
  count?: number;
};

export type SourceHealthStatus =
  | "ok"
  | "ok_empty"
  | "never"
  | "unknown"
  | "failed"
  | "rate_limited"
  | "running"
  | "disabled"
  | "partial"
  | "metadata_only"
  | "auth";

export type SourceAttemptStats = Record<string, number | string | Record<string, number> | null | undefined>;

export type SourceHealthItem = {
  id: number;
  name: string;
  kind: SourceKind | string;
  kind_label: string;
  enabled: boolean;
  status: SourceHealthStatus;
  status_label: string;
  result_kind?: string;
  result_kind_label?: string;
  last_attempt_at: number | null;
  last_attempt_round?: SourceRound | null;
  last_attempt_ok?: boolean | null;
  last_attempt_stop_reason?: string | null;
  last_success_at?: number | null;
  last_recorded_run_at?: number | null;
  last_attempt_recorded?: boolean | null;
  latest_record_kind?: string | null;
  latest_record_kind_label?: string | null;
  gate_blocked?: boolean;
  gate_blocked_at?: number | null;
  last_ok_at: number | null;
  last_result: "ok" | "failed" | "partial" | null;
  last_count: number | null;
  last_new: number | null;
  last_error: string | null;
  last_advice: string | null;
  next_run_at: number | null;
  rate_limit_remaining: number | null;
  backoff_remaining: number | null;
  retry_allowed: boolean;
  retry_reason: string | null;
  retry_after: number | null;
  last_stats?: SourceAttemptStats | null;
  coverage?: SourceCoverage;
  formal?: ExternalApiFormal | null;
  latest_round?: SourceRound | null;
  rounds?: SourceRound[];
  latest_round_id?: number | null;
  last_valid_commit_at?: number | null;
  next_allowed_at?: number | null;
  schedule?: {
    next_run_at: number | null;
    next_allowed_at: number | null;
    retry_allowed: boolean;
    retry_reason: string | null;
    retry_after: number;
    source_rate_limit_remaining: number;
    backoff_remaining: number;
    shared_gate: SourceGate | null;
    worker_backoff_remaining: number;
    worker_backoff_until: number | null;
    worker_running: boolean;
  };
  evidence_quality?: "recorded" | "missing" | "not_applicable";
  outcome?: string;
  outcome_label?: string;
  stop_reason?: string | null;
  stop_reason_label?: string | null;
  stop_stage?: string | null;
  stop_stage_label?: string | null;
  reasons?: SourceReason[];
  gate?: SourceGate | null;
  gate_reason?: string | null;
  gate_remaining?: number;
  consecutive_failures?: number | null;
  diagnosis_group?: string;
  diagnosis_label?: string;
  diagnosis_advice?: string;
  translation?: {
    preference: "zh" | "original";
    preference_label: string;
    counts: {
      total: number;
      ok: number;
      pending: number;
      stale: number;
      failed: number;
      giveup: number;
      skip: number;
    } | null;
  };
};

export type SourceCoverageReport = {
  source_id: number;
  relations: number;
  distinct_hashes: number;
  groups: number;
  source_groups?: number;
  projection_changed_relations?: number;
  logical_groups?: number;
  verified_alias_groups?: number;
  as_of?: number;
  data_version?: number;
  views_consistent?: boolean;
  missing_torrents: number;
  identity_issue: number;
  size: { conflict: number; unknown: number; out_of_range: number; in_range: number };
  time: { conflict: number; trusted: number; unknown: number };
  availability: { unknown: number; known: number };
  metadata?: {
    works: number;
    metadata_only: number;
    with_versions: number;
    fields: Record<string, Record<string, number>>;
    properties: Record<string, number>;
    capabilities?: { route: string; status: string; scope?: string; note?: string }[];
    field_labels?: Record<string, string>;
  };
  identity?: {
    verified_alias_groups: number;
    ambiguous_groups: number;
    unresolved_groups: number;
    verified_alias_relations: number;
    ambiguous_relations: number;
    missing_code_relations: number;
    projection_changed_relations?: number;
  };
  views: {
    default: number;
    total: number;
    all?: number;
    with_downloaded?: number;
    preferred: number;
    excluded: number;
    selected?: number;
  };
  funnel?: {
    source_relations: number;
    raw_groups?: number | null;
    folding_reduction?: number | null;
    default_groups: number;
    user_filtered_groups?: number | null;
    filtered_groups: number;
    with_downloaded_groups: number;
    downloaded_hidden_groups?: number | null;
    preferred_groups: number;
    selected_groups: number;
    preferred_excluded_groups?: number | null;
    view_excluded_groups?: number | null;
    notes?: string[];
  };
  filters: Record<string, unknown>;
};

export type SourcePlan = {
  pending_first: number | null;
  pending_changed: number | null;
  pending_due: number | null;
  pending_incomplete: number | null;
  pending_unknown: number | null;
  pending_redundant: number | null;
  pending_cooldown: number | null;
  pending_actionable: number | null;
  pending_total: number | null;
  pending_oldest_at: number | null;
  pending_age_1d?: number | null;
  pending_age_3d?: number | null;
  pending_age_7d?: number | null;
  pending_total_rows?: number | null;
  pending_scanned?: number | null;
  pending_truncated?: number | null;
  pending_complete?: number | null;
  pending_physical_oldest_at?: number | null;
  pending_redundant_oldest_at?: number | null;
};

export type SourceEvidenceCounters = {
  quality_unknown: number | null;
  quality_conflict: number | null;
  size_conflict: number | null;
  time_conflict: number | null;
  time_trusted: number | null;
  duplicate_conflict: number | null;
  truncated: number | null;
  unknown_size: number | null;
  unknown_time: number | null;
  detail_structure_unknown?: number | null;
  detail_permission_denied?: number | null;
  rating_saved?: number | null;
  rating_schema_changed?: number | null;
  rating_unknown_votes?: number | null;
  identity_matched?: number | null;
  identity_mismatched?: number | null;
  identity_unreadable?: number | null;
  identity_evidence_panel_label?: number | null;
  identity_evidence_title_prefix?: number | null;
  identity_evidence_canonical?: number | null;
  identity_evidence_structured_attribute?: number | null;
};

export type SourceCoverage = {
  applicable?: boolean;
  plan?: SourcePlan | null;
  scanned: number | null;
  attempted: number | null;
  persisted: number | null;
  deferred: number | null;
  coverage_pct: number | null;
  round_pending?: number | null;
  round_pending_oldest_at?: number | null;
  pending_oldest_at: number | null;
  pending_attempted?: number | null;
  out_of_range: number | null;
  unknown_size: number | null;
  unknown_time: number | null;
  versions_new: number | null;
  versions_updated: number | null;
  evidence?: SourceEvidenceCounters;
  known?: { scanned: boolean; attempted: boolean; persisted: boolean };
  external?: SourceExternalCoverage;
  parser?: SourceParserCoverage;
};

export type SourceExternalCoverage = {
  applicable?: boolean;
  lists: number | null;
  movies: number | null;
  details_ok: number | null;
  details_failed: number | null;
  magnets: number | null;
  magnets_rejected: number | null;
  items: number | null;
  pages_read?: number | null;
  movies_rejected?: number | null;
  details_attempted?: number | null;
  magnets_failed?: number | null;
  seeders_unknown?: number | null;
  versions_blocked?: number | null;
  cursor_hit?: number | null;
  cursor_reset?: number | null;
  cursor_wrapped?: number | null;
  cursor_realigned?: number | null;
  cursor_anchor_miss?: number | null;
  cursor_save_failed?: number | null;
  size_text_ok?: number | null;
  size_text_invalid?: number | null;
  size_missing?: number | null;
  size_number_invalid?: number | null;
  size_consistent?: number | null;
  size_mismatch?: number | null;
  size_text_only?: number | null;
  size_number_only?: number | null;
  size_unknown?: number | null;
  time_ok?: number | null;
  time_unknown?: number | null;
  time_invalid?: number | null;
  time_day?: number | null;
  time_minute?: number | null;
  time_second?: number | null;
  date_ok?: number | null;
  date_unknown?: number | null;
  date_invalid?: number | null;
  meta_ok?: number | null;
  meta_invalid?: number | null;
  meta_missing?: number | null;
  meta_legacy?: number | null;
};

export type SourceParserCoverage = {
  entries_seen?: number | null;
  items_kept?: number | null;
  items_dropped?: number | null;
  cross_page_overlap?: number | null;
  seeders_provided?: number | null;
  seeders_zero?: number | null;
  seeders_missing?: number | null;
  seeders_conflict?: number | null;
  seeders_attr?: number | null;
  seeders_field?: number | null;
  seeders_description?: number | null;
  time_source_published?: number | null;
  time_article_only?: number | null;
  time_both?: number | null;
  time_unknown?: number | null;
  time_exact_midnight?: number | null;
};

export type SourceReason = {
  code: string;
  label: string;
  count: number;
};

export type SourceRoundStats = Record<string, number> & {
  outcome?: string;
  round_recorded?: number;
  stop_reason?: string;
  stop_stage?: string;
  reasons?: Record<string, number>;
};

export type SourceRound = {
  id?: number | null;
  at: number;
  ok: boolean;
  outcome?: string;
  outcome_label?: string;
  record_kind?: "actual" | "gate_blocked" | "unknown" | string;
  record_kind_label?: string;
  gate_blocked?: boolean;
  legacy?: boolean;
  stop_reason?: string | null;
  stop_reason_label?: string | null;
  stop_stage?: string | null;
  stop_stage_label?: string | null;
  reasons?: SourceReason[];
  stats: SourceRoundStats;
};

export type SourceRoundsResponse = {
  source_id: number;
  total: number;
  limit: number;
  offset: number;
  items: SourceRound[];
};

export type SourceGate = {
  kind: string;
  reason: string;
  label: string;
  stage: string;
  until: number;
  remaining: number;
  at: number;
};

export type SourceCoverageSummary = {
  scanned: number | null;
  attempted: number | null;
  persisted: number | null;
  deferred: number | null;
  pending_oldest_at: number | null;
  coverage_pct: number | null;
  recent?: {
    scanned: number | null;
    attempted: number | null;
    persisted: number | null;
    round_pending: number | null;
    participants: { scanned: number; attempted: number; persisted: number; round_pending: number };
    ratio_pct: number | null;
    note: string;
  };
  current?: {
    pending: number | null;
    pending_sources: number | null;
    pending_attempted: number | null;
    pending_oldest_at: number | null;
    note: string;
    plan_known?: boolean;
    plan_complete?: boolean;
    plan_truncated_sources?: number;
    plan?: {
      first: number | null;
      changed: number | null;
      due: number | null;
      incomplete: number | null;
      unknown: number | null;
      redundant: number | null;
      cooldown: number | null;
      actionable: number | null;
      total: number | null;
      age_1d: number | null;
      age_3d: number | null;
      age_7d: number | null;
      oldest_at: number | null;
      physical_oldest_at?: number | null;
      redundant_oldest_at?: number | null;
      total_rows?: number | null;
      scanned?: number | null;
      truncated?: number | null;
      complete?: boolean;
    } | null;
  };
  pending_known?: boolean;
  evidence?: Partial<Record<keyof SourceEvidenceCounters, { sum: number; participants: number }>>;
};

export type SourceQualitySummary = {
  units_note: string;
  configured_sources: {
    total: number; enabled: number; disabled: number;
    healthy: number; attention: number; same_site_groups: number;
  };
  groups: {
    kind: string; kind_label: string; total: number; enabled: number;
    healthy: number; attention: number; gate_reason: string | null;
    gate_label: string | null; gate_reason_label: string | null;
    gate_remaining: number; gate_until: number | null; source_ids: number[];
  }[];
  records: {
    available: boolean; known_records: number | null; known_records_7d: number | null;
    known_relations: number | null; relation_events_7d: number | null;
    window_days: number; since: number | null; basis: string;
  };
  unknown_evidence: {
    sum: number | null;
    parts: Record<string, { sum: number | null; participants: number }>;
    note: string;
  };
  last_actual: { counts: Record<string, number>; gate_blocked_sources: number; note: string };
  shared_gates: SourceQualitySummary["groups"];
  translation: {
    total: number; complete: number; ok: number; not_needed: number; pending: number;
    stale: number; failed: number; giveup: number; coverage_pct: number | null;
    sources: number; exceptions: number;
    provider_rate_limited: boolean | null; provider_pause_remaining: number | null;
  };
};

export type SourceHealthSnapshot = {
  generated_at: number;
  items: SourceHealthItem[];
  latest_round?: SourceRound | null;
  summary: {
    total: number;
    enabled: number;
    healthy: number;
    attention: number;
    stat_participants?: number;
    pending_known?: boolean;
    plan_known?: boolean;
    plan_complete?: boolean;
    counts: Record<string, number>;
    evidence?: Partial<Record<keyof SourceEvidenceCounters, { sum: number; participants: number }>>;
    identity_pending?: number;
    quality?: SourceQualitySummary;
  };
  cache?: {
    ttl_sec: number; age_sec: number; ttl_remaining_sec: number;
    hit: boolean; stale: boolean; refresh_requested: boolean;
    refresh_blocked: boolean; version: number; data_as_of: number;
  };
  stale?: boolean;
  stale_error?: string;
  data_as_of?: number;
  data_version?: number;
  discovery?: { new_hashes?: number | null; new_versions: number | null; categories: Record<string, number> | null; since: number | null; anchor: number | null };
  coverage?: SourceCoverageSummary;
  worker: {
    alive: boolean;
    tick_age: number | null;
    last_run: number | null;
    next_run_at: number | null;
    backoff_remaining: number;
    backoff_until: number | null;
    running_source_id: number | null;
    running_source_name: string | null;
    running_since: number | null;
    retrying: boolean;
    error: string | null;
  };
};

export type SourceRetryResponse = {
  ok: boolean;
  started?: boolean;
  source_id?: number;
  name?: string;
  code?: string;
  error?: string;
  detail?: string;
  retry_after?: number;
};

export type DownloadStatus = "added" | "exists" | "completed" | "removed" | "stalled";

export type SourceOption = {
  source_id: number;
  name: string;
  kind: string;
  enabled: boolean;
  via?: string;
  evidence_source: string;
  evidence_rev: string;
  title?: string;
  work_title?: string;
  version_tags?: string;
  size_bytes: number;
  size_conflict?: number | boolean;
  time_conflict?: number | boolean;
  quality_conflict?: number | boolean;
  first_seen?: number | null;
  time_kind?: string | null;
  time_precision?: string | null;
  torrent_posted_at?: number | null;
  source_published_at?: number | null;
  /**
   * 新后端契约：按来源的完整时间证据（旧接口缺省）。
   * 旧接口缺少这些字段时前端保守降级：不借用行级/全局/别源冲突来填本源。
   */
  time_source?: string | null;
  time_date?: string | null;
  time_tz?: string | null;
  time_raw?: string | null;
  time_is_proxy?: boolean | null;
  /**
   * 新后端契约：按来源的发售证据（与 Torrent DTO 同名，旧接口缺省）。
   * 选源时整体替换；旧接口在多来源下保守清空，避免把别源发售日套到当前来源。
   */
  site_release_at?: number | null;
  release_date?: number | null;
  work?: { release_date?: string | null; release_precision?: string | null } | null;
  quality_label?: string | null;
  quality_tier?: number;
  quality_evidence?: string[];
  quality_confidence?: string;
  eligible?: boolean;
  sendable?: boolean;
  availability?: string;
  checked_at?: number | null;
  reasons?: string[];
  reason_text?: string;
};

/** v2026-12-23r: per-hash source relations shown on the card (bounded, read-only). */
export type SourceRelation = {
  source_id: number;
  display_name: string;
  kind: string;
  enabled: boolean;
  via: "owner" | "relation" | string;
  has_magnet: boolean;
  size_bytes: number;
  evidence_status: "verified" | "conflict" | "unavailable" | "unknown" | string;
  /** v2026-12-23t: static evidence pre-check — NOT a live seeder measurement */
  evidence_basis?: "static" | string;
  can_send: boolean;
  selected: boolean;
  reason: string;
  needs_confirmation?: boolean;
  title?: string;
  first_at?: number | null;
  posted_at?: number | null;
};

export type SourceRelationsResponse = {
  infohash: string;
  total: number;
  items: SourceRelation[];
  limit: number;
  offset: number;
  evidence_basis?: string;
};

export type RecommendedVersion = {
  infohash: string;
  title?: string;
  title_zh?: string | null;
  title_zh_status?: string | null;
  title_original?: string | null;
  translation_status?: string | null;
  translation_source_id?: number | null;
  translation_revision_valid?: boolean;
  work_title?: string;
  size_bytes: number;
  quality_label: string;
  quality_tier: number;
  quality_confidence: string;
  quality_evidence: string[];
  eligible: boolean;
  seeders?: number;
  leechers?: number;
  seeders_known?: boolean;
  peers_at?: number;
  source_id?: number | null;
  evidence_source?: string;
  evidence_rev?: string;
};

export type WorkProperty = {
  role: "director" | "producer" | "publisher" | "series" | "genre" | "star" | string;
  property_id: string;
  name: string;
  legacy?: boolean;
};

export type WorkMetadata = {
  source_id?: number;
  work_key: string;
  work_id: string;
  title: string;
  title_source?: string;
  release_date?: string | null;
  release_precision?: string;
  duration_min?: number | null;
  duration_status?: string;
  cover_width?: number | null;
  cover_height?: number | null;
  cover_status?: string;
  metadata_status?: string;
  metadata_revision?: number;
  observed_at?: number;
  properties: WorkProperty[];
  tags: string[];
  similar?: string[];
  version_count?: number;
  metadata_only?: boolean;
  fields?: Record<string, { status: string; source?: string; reason?: string }>;
};

export type Torrent = {
  infohash: string;
  /** 当前来源证据版本；发送/等待必须回传，后端校验防止用过期界面证据 */
  evidence_rev?: string;
  evidence_source?: string;
  size_conflict?: boolean;
  time_conflict?: number | boolean;
  quality_conflict?: number | boolean;
  version_tags?: string;
  work_title?: string;
  /** 后端分组键：有番号用 c:<code_key>，否则 h:<infohash> */
  group_key?: string;
  /** 分组排序使用的权威时间（无则为 null） */
  group_time_at?: number | null;
  /** 提供分组时间的版本 infohash */
  group_time_hash?: string | null;
  /** source_published / first_seen / discovered */
  group_time_kind?: string | null;
  /** second / day / unknown */
  group_time_precision?: string | null;
  /** 日期精度时的来源地日历日期（YYYY-MM-DD）与时区 */
  group_time_date?: string | null;
  group_time_tz?: string | null;
  /** 卡片静态推荐版本（只依据存储的元数据，不做实时探测） */
  recommended_version?: RecommendedVersion | null;
  /** 每条独立 infohash 的启用来源关系与各自证据；发送/等待必须显式选择一个 */
  source_options?: SourceOption[];
  /** 同番号版本总数 */
  version_count?: number;
  /** 当前筛选范围内参与推荐的版本数 */
  scoped_version_count?: number;
  /** 新发现视图中本作品的窗口统计（仅 discover 请求返回） */
  discover_summary?: {
    window_count: number;
    new_version_count: number;
    new_relation_count: number;
    all_count: number;
    latest_event_at: number;
  };
  /** 显式发现范围下该版本满足的发现分类（/api/codes/{code}?discover=） */
  discovery_categories?: string[];
  /** 该版本在发现窗口内的事件时间（入库或新增来源，不是发布时间） */
  discovered_at?: number;
  title: string;
  /** 机器翻译的中文标题；null = 还没翻或不需要翻 */
  title_zh?: string | null;
  title_zh_status?: "pending" | "ok" | "skip" | "failed" | "giveup" | "not_needed" | "stale" | string;
  /** v2026-12-21c：原文标题与来源内译文状态（共享展示标题模型） */
  title_original?: string | null;
  translation_status?: string | null;
  translation_source_id?: number | null;
  translation_revision_valid?: boolean;
  view_url: string;
  size_bytes: number;
  seeders: number;
  leechers: number;
  completed: number;
  /** false = 来源未提供可信活跃度（未知），0 不等于没有做种 */
  seeders_known?: boolean;
  /** 本源保存的原始番号键；不随其他来源改写全局展示键 */
  source_code_key?: string | null;
  /** 全局展示番号与本源原始番号不一致 */
  projection_changed?: boolean;
  /** 本源规范化作品元数据；metadata-only 作品不会出现在版本列表 */
  work?: WorkMetadata | null;
  /** 上游磁力记录 id 与三态标记；null 表示未知，false 表示明确没有 */
  magnet_id?: string;
  is_hd?: boolean | null;
  has_subtitle?: boolean | null;
  /** 只读身份别名解释；不合并原始记录，也不改变发送范围 */
  identity?: {
    status: "verified" | "ambiguous" | "unresolved";
    requested_key: string;
    keys: string[];
    canonical_key: string;
    reason: string;
  };
  /** 同 hash 实测做种时间；0 = 尚未实测，仅有来源提供值 */
  peers_at?: number;
  published_at: number;
  /** 兼容字段：可信种子发布时间；没有时回退到已标注的首次发现时间 */
  posted_at?: number;
  /** 种子自身发布时间（仅源站明确给出时）；未知为 null */
  torrent_posted_at?: number | null;
  /** 源站发布/上传时间（RSS/API/HTML 明确给出时）；未知为 null */
  source_published_at?: number | null;
  /** source_published / source / first_seen / unknown */
  time_kind?: string | null;
  /** second / day / unknown */
  time_precision?: string | null;
  time_source?: string | null;
  /** 日期精度时的来源地日历日期（YYYY-MM-DD）与时区 */
  time_date?: string | null;
  time_tz?: string | null;
  /** 原始时间证据（已截断，仅供核对） */
  time_raw?: string | null;
  /** posted_at 只是首次发现代理，不是真实发布时间 */
  time_is_proxy?: boolean;
  /** 当前行是否来自指定来源视图（来源视图只使用该来源自己的时间） */
  source_view?: boolean;
  /** 我们第一次见到这条种子的时间（JavDB 会新收录很老的片，用它算「收录多久前」） */
  first_seen?: number;
  global_first_seen_at?: number;
  source_first_seen_at?: number | null;
  /** 作品发售日（仅日期精度，不是种子发布时间） */
  release_date?: number | null;
  site_rank?: number | null;
  site_rank_at?: number | null;
  /** 后端契约：当前完整采样快照里是否仍为当前位次；旧响应可能缺字段 */
  site_rank_current?: boolean | null;
  /** current / historical / none；旧响应可能缺字段，缺字段时不得推断为 current */
  site_rank_state?: "current" | "historical" | "none" | string | null;
  /** 站点列表上写的发售日（JavDB 只有日期）；nyaa 那边 published_at 是上传时刻 */
  site_release_at?: number | null;
  /** 来源类型：nyaa / knaben / apibay / javdb / rss */
  source_kind?: string | null;
  category_id: string | null;
  category_name: string | null;
  /** JavDB 详情页抓到的标签（"高清"、"中出"…）；非番号站来源是空数组 */
  tags?: string[];
  /** 片商（JavDB 详情页的「賣片商」） */
  maker?: string | null;
  code?: string | null;
  code_key?: string | null;
  variants?: number;
  /** 同一份文件的去重键：番号（或 infohash）+ 体积桶 */
  payload_key?: string | null;
  /** 同尺寸（同一份文件）的种子条数，含自己；1 = 只有这一条 */
  payload_count?: number;
  /** 同尺寸的其它种子 infohash */
  sibling_infohashes?: string[];
  /** JavDB 观众评分（0–5），null = 还没抓到 */
  rating?: number | null;
  /** 评分人数 */
  rating_votes?: number;
  rating_at?: number | null;
  /** ok / missing（站点没给分）/ error（抓失败） / null（没抓过） */
  rating_status?: string | null;
  /** 最近一次评分尝试：ok / missing / error / login / null（未尝试） */
  rating_attempt_status?: string | null;
  rating_attempted_at?: number | null;
  /** 已脱敏的失败原因（已截断） */
  rating_error?: string | null;
  /** 限流/登录退避截止时间 */
  rating_retry_after?: number | null;
  /** rated / rate_limited / login / error / none / unfetched：卡片和详情统一口径 */
  rating_state?: "rated" | "rate_limited" | "login" | "error" | "none" | "unfetched" | string | null;
  trusted: boolean;
  /** 规则判定的重制/合集标记 */
  remake?: boolean;
  cover: string | null;
  cover_status: "pending" | "ok" | "missing" | string;
  downloaded: boolean;
  /** added/exists = 在 qBittorrent 里；completed = 下完；removed = 加过但后来删了 */
  download_status?: DownloadStatus | null;
  download_finished_at?: number | null;
  /** 同一番号的其它版本下过（4K 下过，720p 也算） */
  code_downloaded?: boolean;
  /** 番号台账状态（completed/removed）；qB 清任务后仍靠它显示「同番号下过」 */
  code_status?: "completed" | "removed" | string | null;
  /** 手动发送撞到死种后，后台已登记候补；卡片按钮显示「已登记」 */
  deferred?: boolean;
  /** qB 任务进度 0..1，持久化在 download_log；任务被删后这是唯一完成证据 */
  download_progress?: number | null;
  /** v2026-12-23r 双层下载语义：当前 hash 的精确状态（never/active/completed/removed/added/unknown） */
  download_state?: "never" | "active" | "completed" | "removed" | "added" | "unknown";
  /** 当前 hash 是否曾发送/在 qB 中（精确，不含同番号其它版本） */
  exact_downloaded?: boolean;
  /** 同番号其它版本的只读历史摘要；ambiguous=true 时不得当作确定历史 */
  same_code_history?: {
    exists: boolean;
    count: number;
    current_hash_in_history: boolean;
    last_at: number | null;
    ambiguous: boolean;
  };
  /** v2026-12-23t 统一下载历史事实（与列表 SQL、版本弹窗、历史 API 同源） */
  current_hash_seen?: boolean;
  current_hash_confirmed?: boolean;
  current_hash_completed?: boolean;
  current_hash_state?: "never" | "active" | "completed" | "removed" | "added" | "unknown";
  work_history_exists?: boolean;
  known_other_hash_count?: number;
  ledger_only?: boolean;
  unknown_hash_history?: boolean;
  ambiguous?: boolean;
  /** 该 hash 的启用来源关系（最多 8 条，含能否发送与原因） */
  source_relations?: SourceRelation[];
  /** v2026-12-23t: 真实关系总数与是否截断（截断列表不得冒充总数） */
  source_relations_total?: number;
  source_relations_truncated?: boolean;
  /** 发售日在未来（预发布），列表里单独提示 */
  upcoming?: boolean;
  viewed?: boolean;
  /** 选择器评估结果（静态元数据预检；live 后为最新实测） */
  quality_label?: string | null;
  quality_tier?: number;
  quality_evidence?: string[];
  quality_confidence?: string;
  eligible?: boolean;
  sendable?: boolean;
  availability?: "available" | "insufficient" | "unprobed" | "expired" | string;
  checked_at?: number | null;
  reasons?: string[];
  reason_text?: string;
  recommended?: boolean;
  wait_candidate?: boolean;
  cover_w?: number | null;
  cover_h?: number | null;
  source_id?: number | null;
  /** 来源可见范围（source_scope）：all / 具体来源筛选用 */
  source_scope?: string | null;
};

export type Category = {
  id: string;
  name: string;
  parent: string | null;
  depth: number;
  label: string;
  count: number;
};

export type FilterOption = { id: string; name: string };

export type CategoryList = {
  categories: Category[];
  filters: FilterOption[];
  base: string;
  counts: Record<string, number>;
};

export type GalleryImage = { path: string; w: number; h: number };

export type TorrentDetail = Torrent & {
  desc_text: string;
  files: { name: string; size: string }[];
  magnet: string | null;
  submitter: string | null;
  torrent_url: string | null;
  images?: GalleryImage[];
  samples?: string[];
  gallery_status?: "idle" | "pending" | "ok" | "empty" | "error" | "disabled";
};

export type SourceWorkField = {
  status: string;
  source?: string;
  reason?: string;
  raw_value?: string | null;
  observed_at?: number;
  revision?: number;
  attempt_status?: string;
  attempt_at?: number;
  truncated?: boolean;
};

export type SourceWork = WorkMetadata & {
  source_id: number;
  fields: Record<string, SourceWorkField>;
};

export type SourceWorkSummary = {
  total: number;
  by_status: Record<string, number>;
  with_versions: number;
  metadata_only: number;
  filtered_total: number;
};

export type SourceWorksResponse = {
  items: SourceWork[];
  total: number;
  limit: number;
  offset: number;
  as_of?: number;
  data_version?: number;
  status?: string;
  status_options?: string[];
  status_labels?: Record<string, string>;
  summary?: SourceWorkSummary;
  capabilities?: { route: string; status: string; scope?: string; note?: string }[];
  field_labels?: Record<string, string>;
};

export type SourceWorkVersion = {
  infohash: string;
  first_at?: number | null;
  last_at?: number | null;
  title?: string | null;
  version_title_raw?: string | null;
  size_bytes?: number | null;
  size_raw?: string | null;
  magnet_id?: string | null;
  is_hd?: number | null;
  has_subtitle?: number | null;
  version_tags?: string | null;
  time_kind?: string | null;
  posted_at?: number | null;
  has_local_item?: boolean;
};

export type SourceWorkDetailResponse = {
  source_id: number;
  work: SourceWork;
  fields: Record<string, SourceWorkField>;
  versions: SourceWorkVersion[];
  as_of?: number;
  data_version?: number;
  capabilities?: { route: string; status: string; scope?: string; note?: string }[];
  field_labels?: Record<string, string>;
  status_labels?: Record<string, string>;
};

export type CodeVersions = {
  code: string;
  code_key: string;
  source_id?: number | null;
  items: Torrent[];
  hit_items?: Torrent[];
  window_items?: Torrent[];
  all_items?: Torrent[];
  hit_count?: number;
  window_count?: number;
  all_count?: number;
  recommended_hash?: string | null;
  threshold?: number;
  probed?: boolean;
  discover?: { category: string; days: number; anchor: number; since?: number } | null;
  scope?: Record<string, unknown>;
  identity?: {
    status: "verified" | "ambiguous" | "unresolved" | string;
    requested_key: string;
    keys: string[];
    canonical_key: string;
    reason: string;
  };
};

export type LiveVersion = {
  infohash: string;
  source_options?: SourceOption[];
  title?: string;
  size_bytes: number;
  seeders: number;
  leechers: number;
  completed: number;
  published_at?: number | null;
  quality_label?: string | null;
  quality_tier?: number;
  quality_evidence?: string[];
  quality_confidence?: string;
  eligible?: boolean;
  sendable?: boolean;
  availability?: string;
  checked_at?: number | null;
  reasons?: string[];
  reason_text?: string;
  recommended?: boolean;
  wait_candidate?: boolean;
};

export type CodeLive = {
  code: string;
  code_key: string;
  items: LiveVersion[];
  checked_at: number;
  cached: boolean;
  recommended_hash?: string | null;
  threshold?: number;
};

export type DiscoverLayerCounts = {
  hashes: number;
  categories: Record<string, number>;
  groups?: number;
  category?: string;
  category_filter_ignored?: boolean;
};
export type DiscoverCounts = {
  anchor: number;
  since: number;
  days: number;
  /** 窗口内全部新收录 hash（不受当前筛选影响） */
  window: DiscoverLayerCounts;
  /** 当前筛选命中：hash / 作品组 / 各分类 facet（facet 保留其它筛选） */
  filtered: DiscoverLayerCounts;
};
export type DiscoverInfo = {
  category: string;
  label?: string;
  counts: DiscoverCounts;
};
export type FeedResponse = {
  items: Torrent[];
  total: number;
  page: number;
  pages: number;
  /** 下一页的游标（无限滚动用）；空串表示到底了 */
  next_cursor?: string;
  /** 新发现视图的固定锚点、窗口计数（仅 discover 请求返回） */
  discover?: DiscoverInfo;
  discover_anchor?: number;
  discover_days?: number;
};

export type DownloadItem = {
  tracked?: boolean;
  infohash: string;
  name?: string;
  code?: string | null;
  code_key?: string | null;
  added_on?: number;
  state?: string;
  progress?: number;
  size?: number;
  downloaded?: number;
  dlspeed?: number;
  upspeed?: number;
  eta?: number;
  num_seeds?: number;
  num_leechs?: number;
  save_path?: string;
  category?: string;
  dl_limit?: number;
};

export type DownloadsResponse = {
  ok: boolean;
  error?: string;
  items: DownloadItem[];
};

export type DeferredStatus =
  | "authorized_waiting"
  | "review_required"
  | "archived"
  | "confirmed_present"
  | "sent"
  | "cancelled"
  | "expired"
  | "waiting";

export type DeferredItem = {
  infohash: string;
  code?: string | null;
  code_key?: string | null;
  title?: string | null;
  title_zh?: string | null;
  title_original?: string | null;
  translation_status?: string | null;
  translation_source_id?: number | null;
  translation_revision_valid?: boolean | null;
  size_bytes?: number;
  seeders?: number;
  leechers?: number;
  completed?: number;
  seeders_known?: boolean;
  status: string;
  status_label?: string;
  status_hint?: string;
  attempts?: number;
  first_at?: number;
  last_at?: number;
  next_at?: number;
  next_in?: number;
  sent_at?: number | null;
  terminal_at?: number | null;
  last_check_at?: number | null;
  error?: string | null;
  last_advice?: string | null;
  checking?: boolean;
  auto_execute?: boolean;
  retry_allowed?: boolean;
  retry_action?: "retry" | "requeue" | null;
  retry_reason?: string | null;
  policy_state?: string;
  policy_reason?: string | null;
  lifecycle_state?: string;
  scope?: string;
  auth_state?: string;
  auth_code_key?: string | null;
  auth_rule_version?: string | null;
  auth_sources?: number[];
  auth_size_min?: number | null;
  auth_size_max?: number | null;
  auth_min_seeders?: number | null;
  auth_expires_at?: number | null;
  auth_operator?: string | null;
  selected_hash?: string | null;
  selected_source_id?: number | null;
  archived_at?: number | null;
  archive_reason?: string | null;
  terminal_reason?: string | null;
  last_reconcile_at?: number | null;
  last_reconcile_reason?: string | null;
  age_sec?: number;
  age_bucket?: string;
  total?: number;
};

export type DeferredStats = {
  total?: number;
  enabled: boolean;
  mode?: "manual";
  worker_alive?: boolean;
  waiting: number;
  sent: number;
  cancelled: number;
  expired: number;
  due: number;
  review?: number;
  authorized_waiting?: number;
  review_required?: number;
  archived?: number;
  confirmed_present?: number;
  terminal?: Record<string, number>;
  by_reason?: Record<string, number>;
  age_buckets?: Record<string, number>;
  review_age_buckets?: Record<string, number>;
  scope_counts?: Record<string, number>;
  review_archive_days?: number;
  interval: number;
  days: number;
  last_run?: number;
  last_tick_at?: number;
  last_sent?: string[];
  error?: string | null;
};

export type WorkCandidate = {
  infohash: string;
  source_id?: number;
  evidence_rev?: string;
  title?: string | null;
  title_zh?: string | null;
  size_bytes?: number;
  seeders?: number;
  leechers?: number;
  seeders_known?: boolean;
  eligible?: boolean;
  sendable?: boolean;
  availability?: string;
  reason_text?: string | null;
  reasons?: string[];
};

export type WorkPreviewItem = {
  code: string;
  code_key: string;
  conclusion: string;
  conclusion_label?: string;
  preview_token?: string;
  candidates?: WorkCandidate[];
  chosen?: WorkCandidate | null;
  probed?: number;
  threshold?: number;
  size_min?: number;
  size_max?: number;
  existing?: DeferredItem | null;
};

export type WorkPreviewResponse = {
  ok: boolean;
  items: WorkPreviewItem[];
  counts: Record<string, number>;
  total: number;
  expires_in?: number;
  rule_version?: string;
  error?: string;
};

export type WorkConfirmItemResult = {
  code: string;
  code_key: string;
  ok: boolean;
  code_error?: string;
  error?: string;
  action?: string;
  selected?: WorkCandidate;
  item?: DeferredItem | null;
};

export type WorkConfirmResponse = {
  ok: boolean;
  items: WorkConfirmItemResult[];
  total: number;
  ok_count: number;
  failed_count: number;
  error?: string;
};

export type DeferredResponse = {
  ok: boolean;
  stats: DeferredStats;
  items: DeferredItem[];
  total?: number;
  limit?: number;
  offset?: number;
  status?: string;
  q?: string;
  sort?: string;
  has_more?: boolean;
};

export type BulkDownloadResponse = {
  ok: boolean;
  action: string;
  total: number;
  succeeded: string[];
  failed: { infohash: string; error: string }[];
};

export type Health = {
  workers?: boolean;
  ok: boolean;
  db: { total: number; with_cover: number; pending_cover: number; newest: number };
  feed: {
    source: string;
    last_run: number;
    last_ok: number | null;
    last_error: string | null;
    item_count: number;
  } | null;
  worker?: {
    feed: {
      alive: boolean;
      tick_age: number | null;
      last_run: number | null;
      runs: number;
      fails: number;
      error: string | null;
    };
    covers: { alive: boolean; tick_age: number | null; queued: number; done: number; failed: number };
    interval_sec: number;
  };
};

export type ProbeResult = {
  auth?: "api_key" | "password";
  ok: boolean;
  version?: string;
  webapi?: string;
  free_space?: number | null;
  latency_ms?: number;
  url?: string;
  categories?: string[];
  save_path?: string | null;
  error?: string;
  categories_error?: string;
};

export type MaintenanceStats = {
  rows: number;
  with_cover: number;
  oldest: number | null;
  db_bytes: number;
  cover_bytes: number;
  cover_files: number;
  gallery_bytes: number;
  gallery_files: number;
  log_bytes: number;
  log_files: number;
  data_bytes: number;
  retain_days: number;
  last_run: number | null;
  last_result: {
    deleted?: number;
    candidates?: number;
    removed_files?: number;
    freed_bytes?: number;
    vacuumed?: boolean;
    skipped?: string;
    dry_run?: boolean;
  } | null;
};


export type MaintenanceOverview = {
  generated_at: number;
  usage: {
    available: boolean;
    complete: boolean;
    truncated: boolean;
    skipped_links: number;
    skipped_mounts: number;
    total_bytes: number;
    total_files: number;
    categories: { key: string; label: string; bytes: number; files: number }[];
    note: string;
  };
  records: { available: boolean; rows: number; with_cover: number };
  backups: {
    available: boolean;
    count: number;
    total_bytes: number;
    latest: { at: number; bytes: number; media: boolean } | null;
    last_recorded_at: number | null;
    keep: number;
    hours: number;
    note: string;
  };
  restore_points: { available: boolean; managed: string; latest: unknown; note: string };
  integrity: {
    status: string;
    checked_at: number | null;
    ok: boolean | null;
    source: string | null;
    note: string;
  };
  translation: {
    available: boolean;
    total: number;
    complete: number;
    ok: number;
    not_needed: number;
    remaining: number;
    pending: number;
    stale: number;
    failed: number;
    giveup: number;
    coverage_pct: number;
    source_count: number;
    worker_alive: boolean;
    queued: number;
    paused: boolean;
    pause_reason: string | null;
    paused_until: number | null;
    provider: string | null;
    provider_label: string | null;
    provider_state: string | null;
    provider_cooling: { provider?: string; seconds?: number }[] | null;
    last_attempt_at: number | null;
  };
  deferred: {
    available: boolean;
    total: number;
    review_required: number;
    authorized_waiting: number;
    due: number;
    sent: number;
    expired: number;
    cancelled: number;
    worker_alive: boolean;
  };
  limits: { max_entries: number; max_depth: number; cache_ttl_sec: number };
  cache: {
    ttl_sec: number;
    age_sec: number;
    ttl_remaining_sec: number;
    hit: boolean;
    refresh_requested: boolean;
    refresh_blocked: boolean;
    version: number;
    data_as_of: number;
  };
};

export type MaintenanceResult = {
  ok: boolean;
  dry_run?: boolean;
  retain_days: number;
  deleted: number;
  candidates: number;
  removed_files: number;
  freed_bytes: number;
  vacuumed: boolean;
  db_bytes: number;
  skipped?: string;
};

export type SettingsMap = Record<string, unknown>;

export type Rule = {
  id: number;
  name: string;
  enabled: boolean;
  priority: number;
  pattern: string;
  exclude: string;
  min_size: number;
  max_size: number;
  min_seeders: number;
  category: string;
  savepath: string;
  tags: string;
  start_paused: boolean | null;
  dry_run: boolean;
  max_per_run: number;
  want_tags: string;
  exclude_tags: string;
  want_maker: string;
  min_score: number;
  min_votes: number;
  created_at?: number;
  last_match?: number | null;
};

export type RuleHit = {
  id: number;
  rule_id: number;
  rule_name?: string | null;
  infohash: string;
  title: string;
  action: string;
  detail: string;
  created_at: number;
};

export type RulePreview = {
  matched: number;
  scanned: number;
  sample: {
    infohash: string;
    title: string;
    size_bytes: number;
    seeders: number;
    code_key: string | null;
  }[];
};

export type AuthStatus = {
  required: boolean;
  authenticated: boolean;
  username: string;
  user: string | null;
  has_password: boolean;
  /** 首次登录必须先设置新用户名和密码 */
  setup_required: boolean;
};


export type SourcePreflight = {
  ok: boolean;
  config_revision?: string;
  status: string;
  readable?: boolean;
  has_candidates?: boolean;
  code?: string;
  error?: string;
  retry_after?: number;
  root?: string | null;
  version?: string | null;
  encoding?: string | null;
  truncated?: boolean;
  counts?: Record<string, number>;
  missing_fields?: Record<string, number>;
  conflicts?: Record<string, number>;
  message?: string;
};

export type SourcePreset = {
  key: string;
  name: string;
  kind: SourceKind;
  url: string;
  params: Record<string, unknown>;
  note: string;
};

export type SourcePresets = {
  items: SourcePreset[];
  kinds: { key: SourceKind; label: string }[];
};

export interface JavdbStatus {
  username: string;
  cookie_set: boolean;
  cookie_at: number;
  cookie_age: number | null;
  ocr_ready: boolean;
  banned?: boolean;
  banned_at?: number;
  last: { at: number; ok: boolean; error: string; attempts: number };
}

export type Facet = { tag?: string; key?: string; label?: string; maker?: string; count: number };
export type JavdbFacets = { categories: Facet[]; tags: Facet[]; makers: Facet[] };

export type TranslateStatus = {
  enabled: boolean;
  provider: "oneshot" | "deeplx" | "off" | string;
  provider_label: string;
  endpoint: string;
  target: string;
  batch: number;
  delay: number;
  done: number;
  pending: number;
  skip: number;
  failed: number;
  giveup: number;
  fallback: string[];
  fallback_label?: string[];
  cooling?: { provider: string; seconds: number }[];
  paused: boolean;
  paused_until: number;
  fails: number;
  last: { at?: number; ok?: boolean; error?: string; count?: number; ms?: number };
};

export type TranslateWorker = {
  alive: boolean;
  tick_age: number | null;
  queued: number;
  runs: number;
  done: number;
  failed: number;
  skipped: number;
  error: string;
  paused: boolean;
};

export type TranslateRecent = {
  infohash: string;
  title: string;
  title_zh: string | null;
  title_zh_status: string;
  title_zh_at: number;
};

export type TranslateOverview = {
  totals: { total: number; ok: number; not_needed: number; pending: number; stale: number; failed: number; giveup: number; skip: number; complete: number; coverage_pct: number };
  sources: { source_id: number; name: string; title_language: string; explicit: boolean; counts: Record<string, number> }[];
  source_count: number;
};

export type TranslateInfo = {
  status: TranslateStatus;
  worker: TranslateWorker;
  recent: TranslateRecent[];
  sample: string;
  providers: { key: string; label: string }[];
  targets: { key: string; label: string }[];
  overview?: TranslateOverview;
};

export type DownloadedCode = {
  code_key: string;
  code: string;
  title?: string | null;
  infohash?: string | null;
  status: string;
  blocked: number;
  times: number;
  first_at?: number | null;
  last_at?: number | null;
  finished_at?: number | null;
  note?: string | null;
};

export type DownloadedCodeList = {
  items: DownloadedCode[];
  total: number;
  page: number;
  pages: number;
  blocked: number;
};

export type IngestSkip = {
  code_key: string;
  code?: string | null;
  title?: string | null;
  infohash?: string | null;
  source_name?: string | null;
  seen_at: number;
};

/** 一个番号的多版本概况：payloads 是「真不同」的份数，rows 是种子行数。 */
export type DuplicateCode = {
  code_key: string;
  code: string | null;
  rows: number;
  payloads: number;
  bytes: number;
  seeders: number;
  last_at: number;
};

export type DuplicateSummary = {
  codes: number;
  rows: number;
  payloads: number;
  same_file_rows: number;
};

export type DuplicateList = {
  summary: DuplicateSummary;
  items: DuplicateCode[];
};

/** 评分抓取的队列状态（设置面板 + DetailModal 都用） */
export type RatingSummary = {
  codes: number;
  rated: number;
  missing: number;
  error: number;
  /** 匿名看不到、需要登录的番号（无码 / FC2） */
  login: number;
  pending: number;
  avg_score: number | null;
  last_at: number;
  enabled: boolean;
  interval_sec: number;
  batch: number;
  delay_ms: number;
  daily_budget: number;
  ttl_days: number;
  used_today: number;
  budget_left: number;
  backoff_until: number;
};

export type RatingPending = {
  code_key: string;
  code?: string | null;
  url?: string | null;
  title?: string | null;
  published_at?: number | null;
};

export type RatingTop = {
  code_key: string;
  code?: string | null;
  score: number;
  votes: number;
  at?: number | null;
};

export type RatingList = {
  summary: RatingSummary;
  pending: RatingPending[];
  top: RatingTop[];
};

export type RatingBackfill = {
  ok: boolean;
  tried: number;
  ok_count?: number;
  missing: number;
  error: number;
  blocked: boolean;
  reason: string;
  budget_left: number;
};

export type RatingOne = {
  ok: boolean;
  code_key: string;
  status: "ok" | "missing" | "error" | string;
  score: number | null;
  votes: number;
  url: string | null;
  error: string;
};

export type NetSlot = {
  slot: string;
  port: number;
  url: string;
  node: string;
  ip: string;
  fails: number;
  /** 还剩多少秒冷却（0 = 可用） */
  cooldown: number;
  last_code: number | null;
  last_ms: number | null;
  ok_at: number;
};

export type NetCore = {
  available: boolean;
  running: boolean;
  pid: number;
  uptime: number;
  version: string;
  config: string;
  restarts: number;
  last_exit: string;
  slots: number;
  ports: number[];
  controller: string;
};

export type NetStatus = {
  core: NetCore;
  provider: { nodes: number; updated_at: number; vehicle: string };
  pool: {
    slots: number;
    cooling: number;
    fails: number;
    parallel: number;
    nodes: number;
    blocked: number;
    slow: number;
    alive: number;
    untested: number;
    last_sweep: number;
  };
  slots: NetSlot[];
  settings: {
    enabled: boolean;
    sub_url: string;
    sub_hours: number;
    slots: number;
    proxy_hosts: string;
    proxy_parallel: number;
    proxy_cooldown_sec: number;
    rotate_on_block: boolean;
    rotate_per_min: number;
    node_filter: string;
    extra_proxies: string;
    slot_port_base: number;
    core_port: number;
    max_delay_ms: number;
    sweep_limit: number;
    sweep_parallel: number;
    sweep_hours: number;
    sweep_auto: boolean;
    sweep_url: string;
    unblock_hours: number;
    prune_hours: number;
    block_after_fails: number;
  };
  log: string[];
};

export type NetNode = {
  node: string;
  delay_ms: number;
  tested_at: number;
  blocked: boolean;
  blocked_reason: string;
  fails: number;
  ip: string;
};

export type NetNodeList = {
  stats: { total: number; blocked: number; slow: number; alive: number; untested: number };
  items: NetNode[];
  max_delay: number;
  last_sweep: number;
};

export type NetSweep = {
  ok: boolean;
  tested: number;
  ok_count: number;
  slow: number;
  dead: number;
  blocked: number;
  reason: string;
};

export type NetProbe = {
  slot: string;
  ok: boolean;
  ip?: string;
  ms: number;
  bytes?: number;
  error?: string;
};

export type NetTest = {
  ok: boolean;
  tested: number;
  passed: number;
  unique_ips: number;
  items: NetProbe[];
  pool: {
    slots: number;
    cooling: number;
    fails: number;
    parallel: number;
    nodes: number;
    blocked: number;
    slow: number;
    alive: number;
    untested: number;
    last_sweep: number;
  };
};

export type NetRotated = {
  ok: boolean;
  items: { slot: string; node: string }[];
  slots: NetSlot[];
};
export type SmartStatus =
  | "in_progress"
  | "sent"
  | "already_present"
  | "not_sent"
  | "no_eligible"
  | "no_live"
  | "unknown"
  | "evidence_changed"
  | "duplicate_review"
  | "unresolved_conflict"
  | "scope_changed"
  | "target_changed"
  | "confirmation_required"
  | "oversize_available"
  | "confirmation_invalid"
  | "busy"
  | "uncertain"
  | "failed";

export type SmartSelected = {
  code: string;
  code_key: string;
  infohash: string;
  source_id: number | null;
  evidence_rev: string;
  source_name: string;
  quality_label: string;
  quality_evidence?: string;
  quality_confidence?: string;
  size_bytes: number;
  seeders: number;
  checked_at: number;
};

export type SmartCandidateSummary = {
  unique_hashes?: number;
  included: number;
  excluded: number;
  probed: number;
  below?: number;
  /** 本次拿到新鲜实测结果的候选数（与候选池大小不同） */
  verified?: number;
  unprobed?: number;
  scope_total?: number;
  scope_truncated?: boolean;
  available: number;
  unknown: number;
  truncated: boolean;
  reason?: string;
  reason_codes?: Record<string, number>;
  primary_reasons?: Record<string, number>;
  /** 有界读取被截断：未覆盖的体积可能不小于当前选择（v18c） */
  maximum_confirmed?: boolean | null;
  limited_comparison?: boolean;
  unverified_larger?: number;
  unverified_equal?: number;
  unprobed_smaller?: number;
  unverified_truncated?: boolean;
  all_below_threshold?: boolean | null;
  confirmed_size_bytes?: number;
};

export type SmartDisposition = "not_attempted" | "confirmed_not_sent" | "may_have_submitted" | "confirmed_present" | "";

export type SmartResult = {
  ok: boolean;
  request_id: string;
  status: SmartStatus;
  error?: string;
  detail?: string;
  reason?: string;
  replayed?: boolean;
  submit_disposition?: SmartDisposition | string;
  policy_version?: number;
  selected?: SmartSelected | null;
  candidate_summary?: SmartCandidateSummary;
  /** v2026-12-23r: >10 GiB 二次确认（一次性 token，绑定目标/来源/大小/证据/范围） */
  confirmation_token?: string;
  expires_at?: number;
  target?: { savepath?: string; category?: string };
  candidates?: SmartSelected[];
  /** P1 JavBus 按需兜底观测字段 */
  fallback_attempted?: boolean;
  fallback_result?: string;
  fallback_count?: number;
  fallback_reason?: string;
  fallback_latency_ms?: number;
  qbit_result?: {
    ok?: boolean;
    accepted?: boolean;
    already?: boolean;
    checked?: boolean;
    error?: string;
    same_code_present?: boolean;
    local_history?: boolean;
    uncertain?: boolean;
    verified_after_error?: boolean;
  };
};

export type FeedScopeResponse = {
  ok: boolean;
  scope_token: string;
  expires_at: number;
  mode: "work" | "exact";
  target: string;
};

export type SmartOperation = {
  request_id: string;
  status: SmartStatus | "in_progress";
  stage: string;
  submit_disposition?: SmartDisposition | string;
  mode: "work" | "exact" | "manual";
  code_key: string;
  infohash: string;
  created_at: number;
  updated_at: number;
  check_at: number | null;
  resolved_at: number | null;
  selected?: SmartSelected | null;
  target?: { qbit_url?: string; savepath?: string; category?: string };
  summary?: SmartCandidateSummary | null;
  result?: Partial<SmartResult> | null;
  error?: string | null;
  policy_version?: number;
};

export type SmartOperationsResponse = {
  ok: boolean;
  items: SmartOperation[];
  total: number;
  /** 用户全部记录数（不受当前筛选影响） */
  global_total?: number;
  limit: number;
  offset: number;
};

export type SmartVerifyResult = {
  ok: boolean;
  request_id: string;
  infohash?: string;
  checked_at: number;
  read_only: boolean;
  target_changed: boolean;
  status: "present" | "absent" | "unavailable" | "target_changed" | "target_unverified" | "not_applicable";
  error?: string;
  found_present?: boolean;
};

export type WatchState = {
  followed_at: number;
  read_through: number;
  read_keys: string[];
  updated_at: number;
};

export type WatchEvent = {
  key: string;
  kind: "new_version" | "new_relation" | string;
  kind_label: string;
  at: number;
  infohash: string;
  code_key: string;
  code: string;
  title: string;
  size_bytes: number;
  size_conflict: number | boolean;
  source_id?: number | null;
  source_name?: string | null;
  source_kind?: string;
  cover_path?: string;
  cover_status?: string;
  downloaded?: boolean;
  download_status?: string | null;
  code_downloaded?: boolean;
  relation?: string;
  read?: boolean;
  source_enabled?: boolean;
  size_known?: boolean;
  send_candidate?: boolean;
  not_send_candidate_reason?: string;
};

export type WatchWork = {
  code_key: string;
  code: string;
  title: string;
  title_zh?: string | null;
  title_original?: string | null;
  translation_status?: string | null;
  translation_source_id?: number | null;
  translation_revision_valid?: boolean | null;
  cover_path?: string;
  cover_status?: string;
  followed_at: number;
  read_through: number;
  latest_at: number;
  latest_event?: WatchEvent | null;
  unread_count: number;
  unread_versions: number;
  unread_relations: number;
  event_count: number;
  version_count: number;
  downloaded?: boolean;
  download_status?: string | null;
  code_downloaded?: boolean;
  missing?: boolean;
  no_source?: boolean;
};

export type WatchSummary = {
  works: number;
  events: number;
  new_versions: number;
  new_relations: number;
  latest_at: number;
};

export type WatchListResponse = {
  ok?: boolean;
  items: WatchWork[];
  total: number;
  limit: number;
  offset: number;
  tab: string;
  sort: string;
  q: string;
  summary: WatchSummary;
};

export type WatchUnreadResponse = WatchSummary & { ok: boolean };

export type WatchItemResponse = {
  ok: boolean;
  followed: boolean;
  code_key: string;
  state?: WatchState;
  events: WatchEvent[];
};

export type WatchFollowResponse = {
  ok: boolean;
  followed: boolean;
  created?: boolean;
  removed?: boolean;
  code_key: string;
  state?: WatchState;
};

export type ExternalApiCheck = {
  at: number;
  result: string;
  result_label: string;
  transport_status: string;
  transport_label: string;
  auth_status: string;
  auth_label: string;
  scope_status: string;
  scope_label: string;
  http_status: number | null;
  message: string;
  advice: string;
  duration_ms: number | null;
};

export type ExternalApiCandidate = {
  configured: boolean;
  name: string;
  service_type: string;
  service_type_label: string;
  service_version: string | null;
  origin: string;
  role: "candidate_only" | "authorized_metadata";
  role_label: string;
  authorization_status: "unknown" | "verified" | "revoked";
  authorization_label: string;
  authorization_verified_at: number | null;
  health_contract: "none" | "metadata_health_v1" | "javbus_api_v1";
  health_contract_label: string;
  credential_set: boolean;
  credential_revision: number;
  evidence_version: number;
  production_enabled: false;
  service_instance: string;
  upstream_identity: null;
  updated_at: number | null;
  last_check: ExternalApiCheck;
  authorization_scope: string;
  authorization_evidence: string;
  formal_sources: ExternalApiFormal[];
  summary_line: string;
  next_step: string;
  can_check: boolean;
  check_blocked_reason: string | null;
  cooldown_remaining: number;
  limits: string;
};

export type ExternalApiFormalConnection = {
  result: string;
  label: string;
  at: number | null;
  http_status: number | null;
  message: string;
  credential_revision: number;
};

export type ExternalApiFormal = {
  id: number;
  name: string;
  kind: "javbus";
  kind_label: string;
  enabled: boolean;
  origin: string;
  contract: string;
  auth_status: "unknown" | "verified" | "revoked";
  auth_label: string;
  auth_scope: string;
  auth_evidence: string;
  auth_verified_at: number | null;
  credential_revision: number;
  evidence_version: number;
  connection: ExternalApiFormalConnection;
  service_instance: string;
  upstream_identity: string | null;
  enabled_at: number | null;
  max_pages: number;
  max_details: number;
  state: "unverified" | "check_required" | "disabled" | "enabled";
  state_label: string;
  next_step: string;
  can_check: boolean;
  can_enable: boolean;
  check_blocked_reason: string | null;
};

export type ExternalApiFormalResult = {
  candidate: ExternalApiCandidate;
  formal: ExternalApiFormal;
};

export type ExternalApiFormalActivateInput = {
  confirm_authorization: boolean;
  authorization_scope: string;
  authorization_evidence: string;
  max_pages?: number;
  max_details?: number;
};

export type ExternalApiCandidateInput = {
  name: string;
  service_type: string;
  service_version: string;
  origin: string;
  role: string;
  authorization_status: string;
  health_contract: string;
  authorization_scope?: string;
  authorization_evidence?: string;
  token?: string;
  clear_token?: boolean;
  confirm_clear?: boolean;
};

/** v2026-12-23r: 只读下载历史（本地 download_log + downloaded_codes 台账，不触 qB） */
export type DownloadHistoryItem = {
  infohash: string;
  status: string;
  added_at?: number | null;
  finished_at?: number | null;
  progress?: number | null;
  ledger_only?: boolean;
  current?: boolean;
  code?: string | null;
  code_key?: string | null;
  title?: string | null;
  size_bytes?: number | null;
  source_id?: number | null;
  source_name?: string | null;
  /** v2026-12-23t：当前版本 / 其他已核实版本 / 仅台账 */
  group?: "current" | "other" | "ledger" | string;
};

export type DownloadHistoryResponse = {
  ok: boolean;
  readonly: boolean;
  requested: { code_key: string; infohash: string };
  identity?: { status?: string; keys?: string[]; reason?: string } | null;
  ambiguous?: boolean;
  count: number;
  groups?: { current?: number; other?: number; ledger?: number };
  items: DownloadHistoryItem[];
};

/** v2026-12-23r: POST /api/downloads 的确认/结果分支 */
export type DownloadResult = {
  ok: boolean;
  name?: string;
  already?: boolean;
  reason?: string;
  duplicate_of?: string | null;
  deferred?: boolean;
  possible_duplicates?: { infohash: string; title?: string; size_bytes?: number }[];
  status?: "confirmation_required" | string;
  confirmation_token?: string;
  expires_at?: number;
  infohash?: string;
  selected?: {
    infohash: string;
    source_id: number;
    size_bytes: number;
    source_name: string;
    evidence_rev: string;
  };
  target?: { savepath?: string; category?: string };
};
