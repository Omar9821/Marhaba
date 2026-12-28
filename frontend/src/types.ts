export type Role = "admin" | "inspector" | "employee" | "owner";
export type Perms = Record<string, boolean>;
export type User = {
  id: string; email: string; name: string; role: Role; employee_id?: string | null; picture?: string | null;
  perms?: Perms; is_owner?: boolean; branch?: { id: string; name: string; activity: string } | null;
};
export type KPI = { id: string; name: string; weight: number; target: number; unit: string };
export type Position = { id: string; name: string; point_value?: number | null; kpis: KPI[]; perf_type?: PerfType; post_weight?: number | null };
export type Employee = {
  id: string; full_name: string; phone: string; email?: string | null; position_id: string; position_name: string;
  hire_date: string; base_salary: number; status: "active" | "inactive";
  perf_type?: PerfType; post_weight?: number | null;
  supervisor?: boolean; supervise_employees?: string[]; show_bonus_amount?: boolean;
};
export type InfType = { id: string; name: string; deduction_type: "points" | "percent" | "amount"; value: number; active: boolean };
export type Infraction = { id: string; employee_id: string; type_id: string; date: string; note: string };
export type Settings = {
  currency: string; bonus_mode: "points" | "salary"; point_value: number; multiplier: number; salary_rate: number;
  max_ratio: number; bonus_cap: number; fund_percent: number; competitive_percent: number; competitive_winners: number;
  max_infractions: number; min_score: number;
};
export type Report = {
  month: string; currency?: string;
  employee: { id: string; full_name: string; position_name: string; base_salary: number; status: string };
  kpis: { kpi_id: string; name: string; unit: string; weight: number; target: number; achieved: number; ratio: number; weighted: number }[];
  daily: { date: string; score: number }[]; days_recorded: number;
  score: number; points_deduction: number; effective_score: number; point_value: number; multiplier: number; bonus_mode: string;
  gross_bonus: number; percent_deduction: number; percent_amount: number; amount_deduction: number;
  infractions: { id: string; date: string; type_id: string; type_name: string; deduction_type: string; value: number; note: string }[];
  infractions_count: number; capped: boolean; eligible: boolean; ineligible_reason: string | null;
  net_bonus: number; fund_share: number; competitive_bonus: number; final_bonus: number;
};
export type CompanyReport = {
  month: string; settings: Settings; employees: Report[];
  totals: { employees: number; final_bonus: number; avg_score: number; infractions: number; fund_pool: number; competitive_pool: number; recreation_fund: number; base_salaries: number };
};

// ---- جدول الأداء والمردودية (نموذج Excel) ----
export type PerfType = string; // معرّف نوع عمولة (قابل للتعديل من الإعدادات)
export type CommissionType = { id: string; label: string; kind: "rate" | "pool"; rate: number; share: number; base_label: string; unit: string; threshold?: number; rate2?: number; tier_cap?: number; daily?: boolean };
export type ImpactGroup = "days" | "hygiene" | "respect" | "none";
export const IMPACT_LABEL: Record<ImpactGroup, string> = { days: "التأخرات والغيابات", hygiene: "الهندام والنظافة", respect: "الاحترام", none: "لا يؤثر" };
export type ViolationType = { code: string; label: string; impact: ImpactGroup; active: boolean; weight?: number; limit?: number };
export type VioItem = { code: string; label: string; weight: number; limit: number; count: number; earned: number; score: number };
export type SheetParams = {
  pass_threshold: number; w_hygiene: number; w_respect: number; loss_limit: number; w_loss: number; days_limit: number; w_days: number;
  fund_ratio: number; pool_rate: number; pool_threshold: number;
  commission_types: CommissionType[]; violation_types: ViolationType[];
};
export const typeOf = (types: CommissionType[] | undefined, id: string | undefined) => (types ?? []).find((t) => t.id === id);
export const typeLabel = (types: CommissionType[] | undefined, id: string | undefined) => typeOf(types, id)?.label ?? "عامل (مجمَّع)";
export const typeBaseLabel = (t?: CommissionType) => (t?.base_label ? `${t.base_label}${t.unit ? ` (${t.unit})` : ""}` : "أساس العمولة");
export type SheetRow = {
  id: string; name: string; perf_type: PerfType; post_weight: number | null;
  hygiene: number | null; respect: "نعم" | "لا" | null; losses: number | null; days: number | null; base: number | null; violations: number; inspections?: number; supervisor?: boolean;
  hits?: { days: number; hygiene: number; respect: number } | null;
  items?: VioItem[] | null; wsum?: number;
  c: number | null; e: number | null; g: number | null; i: number | null; q: number | null; r: number | null;
  s: number | null; t: number | null; u: number | null; status: string;
};
export type Sheet = {
  month: string; params: SheetParams; turnover: number | null; pool: number | null; pool_weights: number; rows: SheetRow[];
  totals: { gross: number; payable: number; gap: number; fund: number; company_keeps: number } | null;
};
export type ViolationRow = {
  employee_id: string; name: string; counts: Record<string, number>; total: number; loss: number; dates: string[];
  day_counts: Record<string, number>; day_loss: number; day_note: string;
  output?: { label: string; unit: string; threshold: number; day_qty: number; month_qty: number; month_excess: number; days: number };
};
export type ViolationLog = {
  month: string; date: string | null; rows: ViolationRow[]; types: ViolationType[]; by_type: { code: string; label: string; count: number }[];
  total: number; employees_with: number; expected_alerts: number; alert_threshold: number; loss_total: number;
  inspections: { date: string; employees: number; violations: number; loss: number }[];
};
export type Announcement = {
  id: string; title: string; body: string; audience: "all" | "employees" | "inspectors" | "selected"; employee_ids: string[];
  created_by: string; created_at: string; read: boolean; read_count?: number;
};
export type Branch = { id: string; name: string; activity: string; active: boolean };
export type BranchStat = {
  id: string; name: string; activity: string; employees: number; turnover: number | null; pool: number | null; gross: number; payable: number; gap: number;
  fund: number; avg_q: number | null; best: { name: string; q: number } | null; worst: { name: string; q: number } | null;
  violations: number; losses: number; inspections: number;
  bonus: number; bonus_pct: number | null; waste_ratio: number | null; profit_before: number | null; profit_after: number | null; bonus_pct_profit: number | null; profit_per_da: number | null;
};
export type HubOverview = { month: string; branches: BranchStat[]; totals: { employees: number; turnover: number; payable: number; gap: number; violations: number; losses: number; avg_q: number | null; bonus: number; bonus_pct: number | null; profit_before: number; profit_after: number; bonus_pct_profit: number | null; profit_per_da: number | null } };

export type WeekStat = { violations: number; violations_prev: number; losses: number; inspections: number; requests_new: number; pending: number; late: number; inquiries_overdue: number };
export type HubWeekly = { from: string; to: string; month: string; totals: WeekStat; branches: (WeekStat & { id: string; name: string; avg_q: number | null; top_violation: { label: string; count: number } | null })[] };

// ---- الطلبات والمراسلة ----
export type MyDocument = { id: string; title: string; version: number; pages: number; updated_at: string; ack_at: string | null };
export type StaffDocument = { id: string; title: string; version: number; pages: number; position_ids: string[]; positions: string[]; updated_at: string; people: { employee_id: string; name: string; position: string; at: string | null; passed_at: string | null; attempts: number }[]; mandatory: boolean; ask: number; quiz: QuizQuestion[] };
export type QuizQuestion = { id?: string; q: string; options: string[]; correct: number; hint: string };
export type GateDoc = { id: string; title: string; version: number; pages: number; ack_at: string | null; quiz: { id: string; q: string; options: { k: number; t: string }[] }[] };
export type FileMeta = { id: string; name: string; type: string; size: number };
export type RequestKind = "complaint" | "leave_exit" | "absence_excuse" | "leave" | "advance" | "question" | "written_inquiry";
export type RequestStatus = "new" | "answered" | "approved" | "rejected" | "issued" | "received" | "closed" | "withdrawn";
export type RequestSummary = {
  id: string; ref: string; kind: RequestKind; kind_label: string; to: "supervisor" | "manager" | "owner"; to_label: string; anonymous: boolean; subject: string; status: RequestStatus; status_label: string;
  employee_id?: string; employee_name: string; position_name: string; created_at: string; updated_at: string; due_at: string | null;
  created_by: string; overdue: boolean; late?: boolean; unread: boolean; replies: number; last_text: string;
};
export type RequestMsg = { id: string; by_id: string; by_name: string; by_role: string; text: string; at: string; type: "message" | "decision"; files?: FileMeta[] };
export type RequestDetail = RequestSummary & {
  fields: Record<string, any>; thread: RequestMsg[]; decision_kind: boolean;
  can_decide: boolean; can_reply: boolean; can_withdraw: boolean; can_close: boolean; is_mine?: boolean; delivered?: { by: string; at: string }; received?: { by: string; at: string }; can_deliver?: boolean; can_receive?: boolean; overlaps?: { name: string; from_date: string; to_date: string }[]; absences?: { date: string; count: number; closed: boolean }[];
};
export type Contact = { user_id: string; name: string; role: string; role_label: string; position_name?: string };
export type ChatItem = { id: string; user_id: string; name: string; role: string; role_label: string; last_text: string; last_at: string | null; mine: boolean; unread: number };
export type ChatMsg = { id: string; mine: boolean; text: string; at: string; files?: FileMeta[] };
export type InboxSummary = { requests: number; chat: number; announcements: number; total: number };

// ---- سجل مخالفات الموظف وأثرها على المنحة ----
export type ViolationEffect = {
  q_before: number | null; q_after: number | null; q_delta: number | null;
  r_before: number | null; r_after: number | null; r_delta: number | null;
  t_before: number | null; t_after: number | null; t_delta: number | null;
};
export type ViolationEntry = {
  id: string; date: string; added_at: string | null; updated_at: string | null; added_by: string; added_by_role: string; added_by_label: string; edited: boolean;
  note: string; loss: number; effect: ViolationEffect;
  items: { code: string; label: string; count: number; impact: ImpactGroup; impact_label: string }[];
};
export type MyViolations = {
  month: string; entries: ViolationEntry[]; count: number; inspections: number; loss_total: number; amount_visible: boolean;
  now: { q: number | null; r: number | null; t: number | null }; clean: { q: number | null; r: number | null; t: number | null };
  rules: { group: string; label: string; text: string }[];
  by_type: { code: string; label: string; impact: ImpactGroup; impact_label: string; count: number; last_date: string | null; last_added_at: string | null; solo_r: number | null; solo_r_delta: number | null }[];
};

export type HubInboxItem = RequestSummary & { branch_id: string; branch_name: string };
export type HubInbox = { items: HubInboxItem[]; unread: number; total: number };
