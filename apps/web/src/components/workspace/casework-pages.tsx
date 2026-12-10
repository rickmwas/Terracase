"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { FormEvent, useEffect, useState } from "react";
import {
  ArrowLeft,
  Download,
  FileText,
  Plus,
} from "lucide-react";
import { DashboardShell } from "@/components/auth/dashboard-shell";
import { ProtectedRoute } from "@/components/auth/protected-route";
import { useAuth } from "@/components/auth/auth-provider";
import type { CaseSummary } from "@/lib/api";
import {
  EmptyState,
  ErrorState,
  formatDate,
  humanize,
  InlineNotice,
  LoadingState,
  Panel,
  StatusBadge,
} from "./ui";
import { useApiResource } from "./use-api-resource";

type CaseDetail = {
  id: string;
  reference: string;
  complaint_id: string;
  complaint_reference: string;
  status: string;
  priority: string | null;
  category: string;
  deadline: string | null;
  registered_at: string | null;
  closed_at: string | null;
  activities: Array<{ id: string; type: string; description: string; created_at: string }>;
};

type CaseDocument = {
  id: string;
  file_name: string;
  category: string;
  content_type: string;
  file_size: number;
  processing_status: string;
  extraction_status: string;
  malware_scan_status: string;
  uploaded_at: string;
};

type CaseTask = {
  id: string;
  title: string;
  description: string | null;
  status: string;
  assigned_to_id: string | null;
  due_at: string | null;
  completed_at: string | null;
};

type InvestigationNote = {
  id: string;
  author_id: string;
  body: string;
  visibility: string;
  created_at: string;
};

type EvidenceObservation = {
  id: string;
  document_id: string | null;
  author_id: string;
  observation: string;
  verified: boolean;
  created_at: string;
};

type Finding = {
  id: string;
  case_id: string;
  author_id: string;
  conclusion: string;
  recommendation: string;
  severity: "minor" | "moderate" | "major" | "severe";
  status: "draft" | "final";
  created_at: string;
};

type Interview = {
  id: string;
  case_id: string;
  author_id: string;
  interviewee_name: string;
  interviewee_role: string | null;
  interview_at: string;
  summary: string;
  created_at: string;
};

type Briefing = {
  id: string;
  version: number;
  status: string;
  content: string;
  approved_at: string | null;
  created_at: string;
  audio: {
    id: string;
    status: string;
    provider: string;
    error_message: string | null;
  } | null;
};

export function InvestigatorCasesPage() {
  const { data, loading, error, reload } = useApiResource<CaseSummary[]>("/api/v1/cases");
  return (
    <ProtectedRoute role="investigator">
      <DashboardShell title="Assigned cases">
        <div className="page-intro"><p>Only cases assigned to your investigator account are returned by the API.</p></div>
        <Panel title="Investigation register">
          {loading ? <LoadingState label="Loading assigned cases" /> : error ? <ErrorState message={error} onRetry={reload} /> : !data?.length ? <EmptyState title="No cases assigned" description="New assignments will appear in this register." /> : (
            <div className="table-wrap"><table className="data-table">
              <thead><tr><th>Case reference</th><th>Category</th><th>Status</th><th>Priority</th><th>Deadline</th><th /></tr></thead>
              <tbody>{data.map((item) => <tr key={item.id}>
                <td><span className="table-primary">{item.reference}</span><span className="table-secondary">Assigned case</span></td>
                <td>{item.category}</td><td><StatusBadge status={item.status} /></td>
                <td>{item.priority ?? "Not set"}</td><td>{item.deadline ? formatDate(item.deadline) : "Not set"}</td>
                <td><Link className="link-inline" href={`/investigator/cases/${item.id}`}>Open case</Link></td>
              </tr>)}</tbody>
            </table></div>
          )}
        </Panel>
      </DashboardShell>
    </ProtectedRoute>
  );
}

export function InvestigatorCaseDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { authorizedRequest, authorizedDownload, user } = useAuth();
  const root = `/api/v1/cases/${id}`;
  const caseResource = useApiResource<CaseDetail>(root);
  const documentsResource = useApiResource<CaseDocument[]>(`${root}/documents`);
  const tasksResource = useApiResource<CaseTask[]>(`${root}/tasks`);
  const notesResource = useApiResource<InvestigationNote[]>(`${root}/investigation/notes`);
  const observationsResource = useApiResource<EvidenceObservation[]>(`${root}/investigation/evidence-observations`);
  const briefingsResource = useApiResource<Briefing[]>(`${root}/investigation/briefings`);
  const findingsResource = useApiResource<Finding[]>(`${root}/investigation/findings`);
  const interviewsResource = useApiResource<Interview[]>(`${root}/investigation/interviews`);
  const [note, setNote] = useState("");
  const [observation, setObservation] = useState("");
  const [observationDocument, setObservationDocument] = useState("");
  const [taskTitle, setTaskTitle] = useState("");
  const [taskDescription, setTaskDescription] = useState("");
  const [taskDue, setTaskDue] = useState("");
  const [reason, setReason] = useState("");
  const [nextStatus, setNextStatus] = useState("");
  const [referralReason, setReferralReason] = useState("");
  const [findingConclusion, setFindingConclusion] = useState("");
  const [findingRecommendation, setFindingRecommendation] = useState("");
  const [findingSeverity, setFindingSeverity] = useState("moderate");
  const [intervieweeName, setIntervieweeName] = useState("");
  const [intervieweeRole, setIntervieweeRole] = useState("");
  const [interviewAt, setInterviewAt] = useState("");
  const [interviewSummary, setInterviewSummary] = useState("");
  const [actionError, setActionError] = useState("");
  const [actionMessage, setActionMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [audioFile, setAudioFile] = useState<{ briefingId: string; url: string } | null>(null);

  const caseData = caseResource.data;
  const canApproveBriefings = user?.role === "admin" || user?.role === "registry_officer";
  const caseListHref = user?.role === "investigator" ? "/investigator/cases" : "/registry/cases";
  const caseListLabel = user?.role === "investigator" ? "Assigned cases" : "Registered cases";
  const availableTransitions: Record<string, string[]> = {
    assigned: ["investigation"],
    investigation: ["resolved"],
    adr: ["investigation", "resolved"],
  };

  async function mutate<T>(path: string, method: "POST" | "PATCH", body?: unknown): Promise<T | null> {
    setBusy(true);
    setActionError("");
    setActionMessage("");
    try {
      const result = await authorizedRequest<T>(path, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
      setActionMessage("The change was recorded.");
      return result;
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "The action could not be completed.");
      return null;
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!briefingsResource.data?.some((item) => ["queued", "processing"].includes(item.audio?.status ?? ""))) return;
    const timer = window.setTimeout(briefingsResource.reload, 2000);
    return () => window.clearTimeout(timer);
  }, [briefingsResource.data, briefingsResource.reload]);

  useEffect(() => () => {
    if (audioFile) URL.revokeObjectURL(audioFile.url);
  }, [audioFile]);

  async function addNote(event: FormEvent) {
    event.preventDefault();
    const result = await mutate<{ id: string }>(`${root}/investigation/notes`, "POST", { body: note });
    if (result) {
      setNote("");
      notesResource.reload();
      caseResource.reload();
    }
  }

  async function addObservation(event: FormEvent) {
    event.preventDefault();
    const result = await mutate<{ id: string }>(`${root}/investigation/evidence-observations`, "POST", {
      document_id: observationDocument || null,
      observation,
    });
    if (result) {
      setObservation("");
      observationsResource.reload();
      caseResource.reload();
    }
  }

  async function submitFinding(event: FormEvent) {
    event.preventDefault();
    const result = await mutate<{ id: string }>(`${root}/investigation/findings`, "POST", {
      conclusion: findingConclusion,
      recommendation: findingRecommendation,
      severity: findingSeverity,
      status: "draft",
    });
    if (result) {
      setFindingConclusion("");
      setFindingRecommendation("");
      findingsResource.reload();
      caseResource.reload();
    }
  }

  async function finalizeFinding(findingId: string) {
    const result = await mutate<{ id: string }>(`${root}/investigation/findings/${findingId}/finalize`, "POST");
    if (result) findingsResource.reload();
  }

  async function submitInterview(event: FormEvent) {
    event.preventDefault();
    const result = await mutate<{ id: string }>(`${root}/investigation/interviews`, "POST", {
      interviewee_name: intervieweeName,
      interviewee_role: intervieweeRole || null,
      interview_at: interviewAt ? new Date(interviewAt).toISOString() : "",
      summary: interviewSummary,
    });
    if (result) {
      setIntervieweeName("");
      setIntervieweeRole("");
      setInterviewAt("");
      setInterviewSummary("");
      interviewsResource.reload();
      caseResource.reload();
    }
  }

  async function createTask(event: FormEvent) {
    event.preventDefault();
    const result = await mutate<{ id: string }>(`${root}/tasks`, "POST", {
      title: taskTitle,
      description: taskDescription || null,
      due_at: taskDue ? new Date(taskDue).toISOString() : null,
    });
    if (result) {
      setTaskTitle("");
      setTaskDescription("");
      setTaskDue("");
      tasksResource.reload();
      caseResource.reload();
    }
  }

  async function completeTask(taskId: string) {
    const result = await mutate<{ id: string }>(`${root}/tasks/${taskId}/complete`, "PATCH");
    if (result) {
      tasksResource.reload();
      caseResource.reload();
    }
  }

  async function transition(event: FormEvent) {
    event.preventDefault();
    if (!nextStatus) return;
    const result = await mutate<{ case_id: string }>(`${root}/status`, "POST", {
      status: nextStatus,
      reason,
    });
    if (result) {
      setNextStatus("");
      setReason("");
      caseResource.reload();
    }
  }

  async function referToAdr(event: FormEvent) {
    event.preventDefault();
    const result = await mutate<{ id: string }>(`/api/v1/adr/cases/${id}/referrals`, "POST", {
      reason: referralReason.trim(),
    });
    if (result) {
      setReferralReason("");
      setActionMessage("The case was referred to ADR.");
      caseResource.reload();
    }
  }

  async function generateBriefing() {
    const result = await mutate<Briefing>(`${root}/investigation/briefings`, "POST");
    if (result) briefingsResource.reload();
  }

  async function approveBriefing(briefingId: string) {
    const result = await mutate(`${root}/investigation/briefings/${briefingId}/approve`, "POST");
    if (result) briefingsResource.reload();
  }

  async function generateAudio(briefingId: string) {
    const result = await mutate(`${root}/investigation/briefings/${briefingId}/audio`, "POST");
    if (result) briefingsResource.reload();
  }

  async function loadAudio(briefingId: string) {
    setBusy(true);
    setActionError("");
    try {
      const file = await authorizedDownload(`${root}/investigation/briefings/${briefingId}/audio/file`);
      const url = URL.createObjectURL(file.blob);
      setAudioFile({ briefingId, url });
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "The audio file could not be loaded.");
    } finally {
      setBusy(false);
    }
  }

  async function downloadDocument(document: CaseDocument) {
    setActionError("");
    try {
      const file = await authorizedDownload(`${root}/documents/${document.id}`);
      const url = URL.createObjectURL(file.blob);
      const anchor = window.document.createElement("a");
      anchor.href = url;
      anchor.download = file.fileName || document.file_name;
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "The document could not be downloaded.");
    }
  }

  const initialLoading = caseResource.loading;
  const hasAdrReferral = caseData?.activities.some((item) => item.type === "adr_referred") ?? false;
  if (initialLoading) {
    return <ProtectedRoute role="investigator"><DashboardShell title="Case workspace"><LoadingState label="Loading case" /></DashboardShell></ProtectedRoute>;
  }

  return (
    <ProtectedRoute role={["investigator", "registry_officer", "admin"]}>
      <DashboardShell title={caseData?.reference ?? "Case workspace"}>
        {caseResource.error || !caseData ? <ErrorState message={caseResource.error ?? "Case not found."} onRetry={caseResource.reload} /> : (
          <>
            <div className="page-intro"><p>Investigation materials and recorded actions for this case.</p><Link className="button button-secondary" href={caseListHref}><ArrowLeft size={15} /> {caseListLabel}</Link></div>
            {actionError && <ErrorState message={actionError} />}
            {actionMessage && <div className="alert alert-success" role="status">{actionMessage}</div>}
            <div className="stat-grid">
              <div className="stat-card"><div className="stat-topline">Current status</div><div className="stat-value"><StatusBadge status={caseData.status} /></div></div>
              <div className="stat-card"><div className="stat-topline">Category</div><strong className="stat-text">{caseData.category}</strong></div>
              <div className="stat-card"><div className="stat-topline">Priority</div><strong className="stat-text">{caseData.priority ?? "Not set"}</strong></div>
              <div className="stat-card"><div className="stat-topline">Deadline</div><strong className="stat-small">{caseData.deadline ? formatDate(caseData.deadline) : "Not set"}</strong></div>
            </div>
            <div className="split-layout">
              <div className="content-stack">
                <Panel title="Case overview" description={`Complaint reference: ${caseData.complaint_reference}`}>
                  <dl className="detail-list">
                    <div><dt>Case reference</dt><dd>{caseData.reference}</dd></div>
                    <div><dt>Complaint record</dt><dd>{caseData.complaint_reference}</dd></div>
                    <div><dt>Registered</dt><dd>{formatDate(caseData.registered_at)}</dd></div>
                    <div><dt>Closed</dt><dd>{caseData.closed_at ? formatDate(caseData.closed_at) : "Not closed"}</dd></div>
                  </dl>
                </Panel>
                <Panel title="Evidence and documents" description="Download access is checked by the backend for every file.">
                  {documentsResource.loading ? <LoadingState label="Loading evidence" /> : documentsResource.error ? <ErrorState message={documentsResource.error} onRetry={documentsResource.reload} /> : !documentsResource.data?.length ? <EmptyState title="No documents available" description="Documents linked to the registered complaint will appear here." /> : (
                    <div className="file-list">{documentsResource.data.map((document) => (
                      <div className="file-row" key={document.id}>
                        <span className="file-row-main"><FileText size={17} /><span><strong>{document.file_name}</strong><small>{document.category} · {(document.file_size / 1024).toFixed(0)} KB · {formatDate(document.uploaded_at)}</small><small>Processing {humanize(document.processing_status)} · malware scan {humanize(document.malware_scan_status)}</small></span></span>
                        <button className="icon-button" type="button" aria-label={`Download ${document.file_name}`} title="Download authorised evidence" onClick={() => downloadDocument(document)}><Download size={16} /></button>
                      </div>
                    ))}</div>
                  )}
                  <InlineNotice tone="warning">Document text extraction runs locally. Automated malware scanning is not configured; verify uploaded files using your approved security process.</InlineNotice>
                </Panel>
                <Panel title="Investigation notes" description="Notes are internal to the investigation workspace.">
                  <form onSubmit={addNote}>
                    <div className="field"><label htmlFor="investigation-note">Add a note</label><textarea id="investigation-note" maxLength={20000} minLength={1} rows={4} required value={note} onChange={(event) => setNote(event.target.value)} /></div>
                    <button className="button button-primary" type="submit" disabled={busy || !note.trim()}><Plus size={15} /> Add note</button>
                  </form>
                  <ResourceState loading={notesResource.loading} error={notesResource.error} reload={notesResource.reload} empty={!notesResource.data?.length} emptyText="No notes recorded." />
                  {notesResource.data?.map((item) => <div className="activity-row" key={item.id}><span><strong>{item.visibility === "internal" ? "Internal note" : humanize(item.visibility)}</strong><small className="preserve-lines">{item.body}</small></span><small>{formatDate(item.created_at)}</small></div>)}
                </Panel>
                <Panel title="Evidence observations">
                  <form onSubmit={addObservation}>
                    <div className="field"><label htmlFor="observation-document">Related document</label><select id="observation-document" value={observationDocument} onChange={(event) => setObservationDocument(event.target.value)}><option value="">No specific document</option>{documentsResource.data?.map((item) => <option value={item.id} key={item.id}>{item.file_name}</option>)}</select></div>
                    <div className="field"><label htmlFor="evidence-observation">Observation</label><textarea id="evidence-observation" maxLength={20000} required rows={3} value={observation} onChange={(event) => setObservation(event.target.value)} /></div>
                    <button className="button button-secondary" type="submit" disabled={busy || !observation.trim()}><Plus size={15} /> Record observation</button>
                  </form>
                  <ResourceState loading={observationsResource.loading} error={observationsResource.error} reload={observationsResource.reload} empty={!observationsResource.data?.length} emptyText="No evidence observations recorded." />
                  {observationsResource.data?.map((item) => <div className="activity-row" key={item.id}><span><strong>{item.document_id ? documentsResource.data?.find((document) => document.id === item.document_id)?.file_name ?? "Linked document" : "General observation"}</strong><small className="preserve-lines">{item.observation}</small></span><small>{formatDate(item.created_at)}</small></div>)}
                </Panel>
                <Panel title="Structured findings" description="Conclusions and recommendations recorded against the investigation.">
                  <form onSubmit={submitFinding}>
                    <div className="field"><label htmlFor="finding-conclusion">Conclusion</label><textarea id="finding-conclusion" minLength={10} maxLength={20000} required rows={3} value={findingConclusion} onChange={(event) => setFindingConclusion(event.target.value)} /></div>
                    <div className="field"><label htmlFor="finding-recommendation">Recommendation</label><textarea id="finding-recommendation" minLength={10} maxLength={20000} required rows={3} value={findingRecommendation} onChange={(event) => setFindingRecommendation(event.target.value)} /></div>
                    <div className="field"><label htmlFor="finding-severity">Severity</label><select id="finding-severity" value={findingSeverity} onChange={(event) => setFindingSeverity(event.target.value)}><option value="minor">Minor</option><option value="moderate">Moderate</option><option value="major">Major</option><option value="severe">Severe</option></select></div>
                    <button className="button button-primary" type="submit" disabled={busy || findingConclusion.trim().length < 10 || findingRecommendation.trim().length < 10}><Plus size={15} /> Record finding</button>
                  </form>
                  <ResourceState loading={findingsResource.loading} error={findingsResource.error} reload={findingsResource.reload} empty={!findingsResource.data?.length} emptyText="No findings recorded yet." />
                  {findingsResource.data?.map((item) => (
                    <div className="activity-row" key={item.id}>
                      <span>
                        <strong>{humanize(item.severity)} severity · {humanize(item.status)}</strong>
                        <small className="preserve-lines"><em>Conclusion:</em> {item.conclusion}</small>
                        <small className="preserve-lines"><em>Recommendation:</em> {item.recommendation}</small>
                      </span>
                      <span>
                        {item.status === "draft" && <button className="text-button" type="button" disabled={busy} onClick={() => finalizeFinding(item.id)}>Finalize</button>}
                        <small>{formatDate(item.created_at)}</small>
                      </span>
                    </div>
                  ))}
                </Panel>
                <Panel title="Interview records" description="Interviews conducted as part of the investigation.">
                  <form onSubmit={submitInterview}>
                    <div className="field"><label htmlFor="interviewee-name">Interviewee name</label><input id="interviewee-name" maxLength={255} required value={intervieweeName} onChange={(event) => setIntervieweeName(event.target.value)} /></div>
                    <div className="field"><label htmlFor="interviewee-role">Interviewee role (optional)</label><input id="interviewee-role" maxLength={255} value={intervieweeRole} onChange={(event) => setIntervieweeRole(event.target.value)} /></div>
                    <div className="field"><label htmlFor="interview-at">Interview date &amp; time</label><input id="interview-at" type="datetime-local" required value={interviewAt} onChange={(event) => setInterviewAt(event.target.value)} /></div>
                    <div className="field"><label htmlFor="interview-summary">Summary</label><textarea id="interview-summary" minLength={10} maxLength={20000} required rows={3} value={interviewSummary} onChange={(event) => setInterviewSummary(event.target.value)} /></div>
                    <button className="button button-secondary" type="submit" disabled={busy || !intervieweeName.trim() || interviewSummary.trim().length < 10 || !interviewAt}><Plus size={15} /> Record interview</button>
                  </form>
                  <ResourceState loading={interviewsResource.loading} error={interviewsResource.error} reload={interviewsResource.reload} empty={!interviewsResource.data?.length} emptyText="No interviews recorded yet." />
                  {interviewsResource.data?.map((item) => (
                    <div className="activity-row" key={item.id}>
                      <span>
                        <strong>{item.interviewee_name}{item.interviewee_role ? ` — ${item.interviewee_role}` : ""}</strong>
                        <small className="preserve-lines">{item.summary}</small>
                      </span>
                      <small>{formatDate(item.interview_at)}</small>
                    </div>
                  ))}
                </Panel>
                <Panel title="Case history">
                  {!caseData.activities.length ? <EmptyState title="No activity recorded" description="Recorded case activity will appear here." /> : <div className="activity-list">{caseData.activities.map((item) => <div className="activity-row" key={item.id}><span><strong>{humanize(item.type)}</strong><small>{item.description}</small></span><small>{formatDate(item.created_at)}</small></div>)}</div>}
                </Panel>
              </div>
              <div className="content-stack">
                <Panel title="Update case status" description="Only transitions allowed for your role are offered.">
                  {availableTransitions[caseData.status]?.length ? (
                    <form onSubmit={transition}>
                      <div className="field"><label htmlFor="next-status">Next status</label><select id="next-status" required value={nextStatus} onChange={(event) => setNextStatus(event.target.value)}><option value="">Choose a status</option>{availableTransitions[caseData.status].map((item) => <option value={item} key={item}>{humanize(item)}</option>)}</select></div>
                      <div className="field"><label htmlFor="transition-reason">Reason</label><textarea id="transition-reason" minLength={3} maxLength={2000} required rows={3} value={reason} onChange={(event) => setReason(event.target.value)} /></div>
                      <button className="button button-primary" type="submit" disabled={busy || !nextStatus || reason.trim().length < 3}>Record status change</button>
                    </form>
                  ) : <p className="muted-copy">No investigator transition is available from this status. ADR referral and case closure actions remain controlled by their respective workflows.</p>}
                </Panel>
                {caseData.status === "investigation" && !hasAdrReferral && (
                  <Panel title="Refer case to ADR" description="Referral updates the case status and creates an ADR referral record.">
                    <form onSubmit={referToAdr}>
                      <div className="field"><label htmlFor="adr-referral-reason">Reason for referral</label><textarea id="adr-referral-reason" minLength={10} maxLength={5000} required rows={4} value={referralReason} onChange={(event) => setReferralReason(event.target.value)} /></div>
                      <button className="button button-secondary" type="submit" disabled={busy || referralReason.trim().length < 10}>Refer to ADR</button>
                    </form>
                  </Panel>
                )}
                {(caseData.status === "adr" || hasAdrReferral) && (
                  <InlineNotice tone="info">An ADR referral is already recorded for this case. Manage it through the ADR workspace when it is assigned to an officer.</InlineNotice>
                )}
                <Panel title="Investigation tasks" description="Tasks are recorded against this case.">
                  <form onSubmit={createTask}>
                    <div className="field"><label htmlFor="task-title">Task title</label><input id="task-title" maxLength={255} required value={taskTitle} onChange={(event) => setTaskTitle(event.target.value)} /></div>
                    <div className="field"><label htmlFor="task-description">Description</label><textarea id="task-description" maxLength={10000} rows={3} value={taskDescription} onChange={(event) => setTaskDescription(event.target.value)} /></div>
                    <div className="field"><label htmlFor="task-due">Due date</label><input id="task-due" type="datetime-local" value={taskDue} onChange={(event) => setTaskDue(event.target.value)} /></div>
                    <button className="button button-secondary" type="submit" disabled={busy || !taskTitle.trim()}><Plus size={15} /> Create task</button>
                  </form>
                  <ResourceState loading={tasksResource.loading} error={tasksResource.error} reload={tasksResource.reload} empty={!tasksResource.data?.length} emptyText="No tasks recorded." />
                  {tasksResource.data?.map((task) => <div className="activity-row" key={task.id}><span><strong>{task.title} <StatusBadge status={task.status} /></strong><small>{task.description || "No description"}{task.due_at ? ` · Due ${formatDate(task.due_at)}` : ""}</small></span>{task.status !== "completed" && <button className="text-button" type="button" disabled={busy} onClick={() => completeTask(task.id)}>Complete</button>}</div>)}
                </Panel>
                <Panel title="Written briefing" description="Drafts require registry approval before they can be converted to audio.">
                  <button className="button button-secondary" type="button" disabled={busy} onClick={generateBriefing}>Generate written briefing</button>
                  <ResourceState loading={briefingsResource.loading} error={briefingsResource.error} reload={briefingsResource.reload} empty={!briefingsResource.data?.length} emptyText="No written briefings recorded." />
                  {briefingsResource.data?.map((item) => (
                    <details className="briefing-item" key={item.id}>
                      <summary><span>Version {item.version}</span><StatusBadge status={item.status} /></summary>
                      <pre>{item.content}</pre>
                      <small>Created {formatDate(item.created_at)}</small>
                      {canApproveBriefings && item.status === "draft" && (
                        <button className="button button-secondary" type="button" disabled={busy} onClick={() => approveBriefing(item.id)}>Approve briefing</button>
                      )}
                      {item.status === "approved" && (
                        <div className="content-stack">
                          {!item.audio || item.audio.status === "failed" ? (
                            <button className="button button-secondary" type="button" disabled={busy} onClick={() => generateAudio(item.id)}>{item.audio ? "Retry audio generation" : "Generate audio"}</button>
                          ) : item.audio.status === "queued" || item.audio.status === "processing" ? (
                            <p className="muted-copy">Audio generation {humanize(item.audio.status)}…</p>
                          ) : (
                            <>
                              <p className="muted-copy">Audio generated with {item.audio.provider}.</p>
                              <button className="button button-secondary" type="button" disabled={busy} onClick={() => loadAudio(item.id)}>Load audio</button>
                              {audioFile?.briefingId === item.id && <audio controls preload="metadata" src={audioFile.url}>Audio playback is not supported by this browser.</audio>}
                            </>
                          )}
                          {item.audio?.error_message && <InlineNotice tone="warning">{item.audio.error_message}</InlineNotice>}
                        </div>
                      )}
                    </details>
                  ))}
                </Panel>
              </div>
            </div>
          </>
        )}
      </DashboardShell>
    </ProtectedRoute>
  );
}

export function AdvocateCasesPage() {
  const { data, loading, error, reload } = useApiResource<Array<{ id: string; reference: string; status: string; created_at: string }>>("/api/v1/advocate/cases");
  return (
    <ProtectedRoute role="advocate">
      <DashboardShell title="Authorised cases">
        <div className="page-intro"><p>Access appears only after the registry explicitly authorises your advocate account.</p></div>
        <Panel title="Case access register">
          {loading ? <LoadingState label="Loading authorised cases" /> : error ? <ErrorState message={error} onRetry={reload} /> : !data?.length ? <EmptyState title="No authorised cases" description="If you believe a matter should be available, contact the registry. Entering a case reference does not grant access." /> : (
            <div className="table-wrap"><table className="data-table">
              <thead><tr><th>Case reference</th><th>Status</th><th>Authorised since</th><th /></tr></thead>
              <tbody>{data.map((item) => <tr key={item.id}><td className="table-primary">{item.reference}</td><td><StatusBadge status={item.status} /></td><td>{formatDate(item.created_at)}</td><td><Link className="link-inline" href={`/advocate/cases/${item.id}`}>Open</Link></td></tr>)}</tbody>
            </table></div>
          )}
        </Panel>
      </DashboardShell>
    </ProtectedRoute>
  );
}

type AdvocateResponse = {
  id: string;
  advocate_id: string;
  response_text: string;
  status: string;
  created_at: string;
};

export function AdvocateCaseDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { authorizedRequest } = useAuth();
  const caseResource = useApiResource<CaseDetail>(`/api/v1/cases/${id}`);
  const responseResource = useApiResource<AdvocateResponse[]>(`/api/v1/advocate/cases/${id}/responses`);
  const [responseText, setResponseText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  async function submitResponse(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await authorizedRequest(`/api/v1/advocate/cases/${id}/responses`, {
        method: "POST",
        body: JSON.stringify({ response_text: responseText }),
      });
      setResponseText("");
      setMessage("Your response was recorded by the API.");
      responseResource.reload();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Your response could not be submitted.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <ProtectedRoute role="advocate">
      <DashboardShell title={caseResource.data?.reference ?? "Authorised case"}>
        {caseResource.loading ? <LoadingState label="Loading authorised case" /> : caseResource.error || !caseResource.data ? <ErrorState message={caseResource.error ?? "Case not found or access not granted."} onRetry={caseResource.reload} /> : (
          <>
            <div className="page-intro"><p>Details shown here are limited to data returned for your authorised case access.</p><Link className="button button-secondary" href="/advocate/cases"><ArrowLeft size={15} /> Authorised cases</Link></div>
            {error && <ErrorState message={error} />}
            {message && <div className="alert alert-success" role="status">{message}</div>}
            <div className="split-layout">
              <Panel title={`Case ${caseResource.data.reference}`} description={`Related complaint: ${caseResource.data.complaint_reference}`}>
                <dl className="detail-list">
                  <div><dt>Category</dt><dd>{caseResource.data.category}</dd></div>
                  <div><dt>Status</dt><dd><StatusBadge status={caseResource.data.status} /></dd></div>
                  <div><dt>Registered</dt><dd>{formatDate(caseResource.data.registered_at)}</dd></div>
                </dl>
                <InlineNotice tone="info">The backend does not expose complaint details or supporting evidence to advocate accounts through these routes.</InlineNotice>
              </Panel>
              <Panel title="Submit a response" description="The response will be recorded against this authorised case.">
                <form onSubmit={submitResponse}>
                  <div className="field"><label htmlFor="advocate-response">Response</label><textarea id="advocate-response" minLength={1} maxLength={20000} rows={7} required value={responseText} onChange={(event) => setResponseText(event.target.value)} /></div>
                  <button className="button button-primary" type="submit" disabled={busy || !responseText.trim()}>{busy ? "Submitting…" : "Submit response"}</button>
                </form>
              </Panel>
            </div>
            <Panel title="Recorded responses">
              {responseResource.loading ? <LoadingState label="Loading responses" /> : responseResource.error ? <ErrorState message={responseResource.error} onRetry={responseResource.reload} /> : !responseResource.data?.length ? <EmptyState title="No responses recorded" description="Responses submitted through this portal will appear here." /> : (
                <div className="activity-list">{responseResource.data.map((item) => <div className="activity-row" key={item.id}><span><strong><StatusBadge status={item.status} /></strong><small className="preserve-lines">{item.response_text}</small></span><small>{formatDate(item.created_at)}</small></div>)}</div>
              )}
            </Panel>
          </>
        )}
      </DashboardShell>
    </ProtectedRoute>
  );
}

function ResourceState({
  loading,
  error,
  reload,
  empty,
  emptyText,
}: {
  loading: boolean;
  error: string | null;
  reload: () => void;
  empty: boolean;
  emptyText: string;
}) {
  if (loading) return <LoadingState />;
  if (error) return <ErrorState message={error} onRetry={reload} />;
  if (empty) return <p className="muted-copy">{emptyText}</p>;
  return null;
}
