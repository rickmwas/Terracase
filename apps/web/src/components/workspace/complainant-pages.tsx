"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { FormEvent, useEffect, useMemo, useState, type ChangeEvent } from "react";
import { ArrowLeft, ArrowUpRight, FilePlus2, FileText, Upload } from "lucide-react";
import { DashboardShell } from "@/components/auth/dashboard-shell";
import { ProtectedRoute } from "@/components/auth/protected-route";
import type { ComplaintCategory, ComplaintDetail, ComplaintSummary, ComplaintTimelineEntry } from "@/lib/api";
import {
  EmptyState,
  ErrorState,
  formatCurrency,
  formatDate,
  humanize,
  InlineNotice,
  LoadingState,
  Panel,
  StatusBadge,
} from "./ui";
import { useApiResource } from "./use-api-resource";
import { useAuth } from "@/components/auth/auth-provider";
import { getComplaintStepError } from "@/lib/complaint-form-validation.mjs";

const uploadAccept = ".pdf,.jpg,.jpeg,.png,.txt,.docx";
const maximumUploadBytes = 10 * 1024 * 1024;

export function ComplainantComplaintsPage() {
  const { data, loading, error, reload } = useApiResource<ComplaintSummary[]>("/api/v1/complaints/my");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const complaints = data ?? [];
  const visible = complaints.filter((item) => {
    const matchesQuery = `${item.reference} ${item.title} ${item.category}`.toLowerCase().includes(query.toLowerCase());
    return matchesQuery && (status === "all" || item.status === status);
  });
  const statuses = Array.from(new Set(complaints.map((item) => item.status)));

  return (
    <ProtectedRoute role="complainant">
      <DashboardShell title="My complaints">
        <div className="page-intro">
          <p>Search your submissions and open a complaint to see its recorded status and available actions.</p>
          <Link className="button button-primary" href="/complainant/complaints/new"><FilePlus2 size={16} /> Submit complaint</Link>
        </div>
        <Panel title="Complaint register" description="Only complaints linked to your account are returned.">
          {loading ? <LoadingState label="Loading your complaints" /> : error ? <ErrorState message={error} onRetry={reload} /> : complaints.length === 0 ? (
            <EmptyState title="No complaints submitted" description="Your submitted complaints will be listed here." action={<Link className="button button-primary" href="/complainant/complaints/new">Start a complaint</Link>} />
          ) : (
            <>
              <div className="toolbar">
                <div className="search-control">
                  <FileText size={15} aria-hidden="true" />
                  <input aria-label="Search complaints" placeholder="Search reference, subject or category" value={query} onChange={(event) => setQuery(event.target.value)} />
                </div>
                <div className="field">
                  <label className="field-label" htmlFor="complaint-status">Status</label>
                  <select id="complaint-status" value={status} onChange={(event) => setStatus(event.target.value)}>
                    <option value="all">All statuses</option>
                    {statuses.map((item) => <option value={item} key={item}>{humanize(item)}</option>)}
                  </select>
                </div>
              </div>
              {visible.length === 0 ? <EmptyState title="No matching complaints" description="Adjust the search term or status filter." /> : (
                <div className="table-wrap">
                  <table className="data-table">
                    <thead><tr><th>Reference</th><th>Complaint</th><th>Amount claimed</th><th>Status</th><th>Submitted</th><th /></tr></thead>
                    <tbody>{visible.map((item) => (
                      <tr key={item.id}>
                        <td><span className="table-primary">{item.reference}</span></td>
                        <td><span className="table-primary">{item.title}</span><span className="table-secondary">{item.category}</span></td>
                        <td>{item.claimed_amount ? formatCurrency(item.claimed_amount, item.claimed_currency) : "Not provided"}</td>
                        <td><StatusBadge status={item.status} /></td>
                        <td>{formatDate(item.created_at)}</td>
                        <td><Link className="link-inline" href={`/complainant/complaints/${item.id}`}>Open</Link></td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </Panel>
      </DashboardShell>
    </ProtectedRoute>
  );
}

type ComplaintForm = {
  title: string;
  description: string;
  category: string;
  advocate_name: string;
  advocate_law_firm: string;
  advocate_reference: string;
  advocate_contact: string;
  complainant_phone: string;
  complainant_address: string;
  preferred_communication: string;
  incident_date: string;
  amount_involved: string;
  claimed_amount: string;
  claimed_currency: string;
  matter_reference: string;
  other_parties: string;
  declaration_accepted: boolean;
  privacy_accepted: boolean;
};

const initialForm: ComplaintForm = {
  title: "",
  description: "",
  category: "",
  advocate_name: "",
  advocate_law_firm: "",
  advocate_reference: "",
  advocate_contact: "",
  complainant_phone: "",
  complainant_address: "",
  preferred_communication: "email",
  incident_date: "",
  amount_involved: "",
  claimed_amount: "",
  claimed_currency: "KES",
  matter_reference: "",
  other_parties: "",
  declaration_accepted: false,
  privacy_accepted: false,
};

export function NewComplainantComplaintPage() {
  const { data: categories, loading: categoriesLoading, error: categoriesError, reload: reloadCategories } =
    useApiResource<ComplaintCategory[]>("/api/v1/complaints/categories");
  const { authorizedRequest } = useAuth();
  const router = useRouter();
  const [form, setForm] = useState(initialForm);
  const [files, setFiles] = useState<File[]>([]);
  const [step, setStep] = useState(0);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [createdComplaint, setCreatedComplaint] = useState<{ id: string; reference: string } | null>(null);

  function update<K extends keyof ComplaintForm>(key: K, value: ComplaintForm[K]) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function continueForm() {
    setError("");
    const validationError = getComplaintStepError(step, form);
    if (validationError) {
      setError(validationError);
      return;
    }
    setStep((current) => current + 1);
  }

  function validateFiles(selected: File[]) {
    const oversized = selected.find((file) => file.size > maximumUploadBytes);
    if (oversized) return `${oversized.name} exceeds the 10 MB limit.`;
    const unsupported = selected.find((file) => ![
      "application/pdf",
      "image/jpeg",
      "image/png",
      "text/plain",
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ].includes(file.type));
    if (unsupported) return `${unsupported.name} is not a supported file type.`;
    return "";
  }

  function selectFiles(event: ChangeEvent<HTMLInputElement>) {
    const selected = Array.from(event.target.files ?? []);
    const validation = validateFiles(selected);
    if (validation) {
      setError(validation);
      event.target.value = "";
      return;
    }
    setError("");
    setFiles(selected);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    if (createdComplaint) return;
    if (!form.declaration_accepted || !form.privacy_accepted) {
      setError("Confirm the declaration and privacy acknowledgement before submitting.");
      return;
    }
    if (getComplaintStepError(1, form)) {
      setError("Complete the required complaint details before submitting.");
      setStep(1);
      return;
    }
    setSubmitting(true);
    try {
      const payload = {
        ...form,
        title: form.title.trim(),
        description: form.description.trim(),
        category: form.category,
        incident_date: form.incident_date ? new Date(form.incident_date).toISOString() : null,
        claimed_amount: form.claimed_amount || null,
        claimed_currency: form.claimed_currency,
      };
      const created = await authorizedRequest<{ id: string; reference: string }>("/api/v1/complaints", {
        method: "POST",
        body: JSON.stringify(payload),
      });

      setCreatedComplaint(created);
      const failedUploads: string[] = [];
      for (const file of files) {
        const body = new FormData();
        body.append("file", file);
        const path = `/api/v1/complaints/${created.id}/documents?document_type=${encodeURIComponent("Supporting document")}`;
        try {
          await authorizedRequest<{ id: string }>(path, { method: "POST", body });
        } catch (caught) {
          const reason = caught instanceof Error ? caught.message : "The upload request failed.";
          failedUploads.push(`${file.name}: ${reason}`);
        }
      }
      if (failedUploads.length > 0) {
        setError(`Complaint ${created.reference} was submitted, but some documents could not be uploaded: ${failedUploads.join("; ")}`);
        return;
      }
      router.replace(`/complainant/complaints/${created.id}`);
    } catch (caught) {
      setError(
        caught instanceof Error
          ? caught.message
          : "The request failed. Check your connection before trying again.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  const categoryOptions = useMemo(() => categories ?? [], [categories]);
  const steps = ["Contact", "Complaint", "Documents", "Review"];

  return (
    <ProtectedRoute role="complainant">
      <DashboardShell title="Submit a complaint">
        <div className="page-intro"><p>Provide the information you have. Required fields are marked; you can return to previous sections before submitting.</p></div>
        <Panel className="form-panel">
          <div className="stepper" aria-label={`Step ${step + 1} of ${steps.length}`}>
            {steps.map((label, index) => (
              <div className={`stepper-item${index === step ? " is-current" : ""}${index < step ? " is-complete" : ""}`} key={label}>
                <span>{index + 1}. {label}</span><span className="stepper-line" />
              </div>
            ))}
          </div>
          {categoriesError && <ErrorState message={categoriesError} onRetry={reloadCategories} />}
          {error && <ErrorState message={error} />}
          {createdComplaint && (
            <div className="form-actions">
              <InlineNotice tone="warning">The complaint has already been submitted. Continue from its record rather than submitting it again.</InlineNotice>
              <Link className="button button-secondary" href={`/complainant/complaints/${createdComplaint.id}`}>Open {createdComplaint.reference}</Link>
            </div>
          )}
          <form onSubmit={submit}>
            {step === 0 && (
              <>
                <h2 className="form-section-title">Your contact information</h2>
                <p className="form-section-copy">Contact details help the registry communicate about this complaint.</p>
                <div className="form-grid">
                  <div className="field"><label htmlFor="complainant-phone">Phone number</label><input id="complainant-phone" autoComplete="tel" value={form.complainant_phone} onChange={(event) => update("complainant_phone", event.target.value)} /></div>
                  <div className="field"><label htmlFor="preferred-communication">Preferred communication</label><select id="preferred-communication" value={form.preferred_communication} onChange={(event) => update("preferred_communication", event.target.value)}><option value="email">Email</option><option value="phone">Phone</option><option value="post">Post</option></select></div>
                  <div className="field field-span"><label htmlFor="complainant-address">Postal or physical address</label><textarea id="complainant-address" rows={3} value={form.complainant_address} onChange={(event) => update("complainant_address", event.target.value)} /></div>
                </div>
              </>
            )}
            {step === 1 && (
              <>
                <h2 className="form-section-title">Complaint and advocate details</h2>
                <p className="form-section-copy">Enter details about the advocate and the matter, if known.</p>
                <div className="form-grid">
                  <div className="field field-span"><label htmlFor="complaint-title">Complaint subject <span className="required-mark">*</span></label><input id="complaint-title" minLength={5} maxLength={255} required value={form.title} onChange={(event) => update("title", event.target.value)} /></div>
                  <div className="field"><label htmlFor="complaint-category">Category <span className="required-mark">*</span></label><select id="complaint-category" required value={form.category} onChange={(event) => update("category", event.target.value)} disabled={categoriesLoading || categoryOptions.length === 0}><option value="">{categoriesLoading ? "Loading categories…" : "Select a category"}</option>{categoryOptions.map((item) => <option key={item.id} value={item.name}>{item.name}</option>)}</select>{categoryOptions.length === 0 && !categoriesLoading && !categoriesError && <small className="field-hint">No active categories are configured. Contact the registry before submitting.</small>}</div>
                  <div className="field"><label htmlFor="incident-date">Relevant date</label><input id="incident-date" type="date" value={form.incident_date} onChange={(event) => update("incident_date", event.target.value)} /></div>
                  <div className="field"><label htmlFor="advocate-name">Advocate name</label><input id="advocate-name" value={form.advocate_name} onChange={(event) => update("advocate_name", event.target.value)} /></div>
                  <div className="field"><label htmlFor="law-firm">Law firm</label><input id="law-firm" value={form.advocate_law_firm} onChange={(event) => update("advocate_law_firm", event.target.value)} /></div>
                  <div className="field"><label htmlFor="advocate-reference">Advocate reference</label><input id="advocate-reference" value={form.advocate_reference} onChange={(event) => update("advocate_reference", event.target.value)} /></div>
                  <div className="field"><label htmlFor="advocate-contact">Known advocate contact</label><input id="advocate-contact" value={form.advocate_contact} onChange={(event) => update("advocate_contact", event.target.value)} /></div>
                  <div className="field"><label htmlFor="matter-reference">Matter reference</label><input id="matter-reference" value={form.matter_reference} onChange={(event) => update("matter_reference", event.target.value)} /></div>
                  <div className="field"><label htmlFor="amount-involved">Amount involved (description)</label><input id="amount-involved" value={form.amount_involved} onChange={(event) => update("amount_involved", event.target.value)} /></div>
                  <div className="field"><label htmlFor="claimed-amount">Amount claimed</label><input id="claimed-amount" type="number" min="0" step="0.01" value={form.claimed_amount} onChange={(event) => update("claimed_amount", event.target.value)} /></div>
                  <div className="field"><label htmlFor="claimed-currency">Currency (ISO 4217)</label><input id="claimed-currency" minLength={3} maxLength={3} pattern="[A-Z]{3}" value={form.claimed_currency} onChange={(event) => update("claimed_currency", event.target.value.toUpperCase())} /></div>
                  <div className="field field-span"><label htmlFor="other-parties">Other parties involved</label><textarea id="other-parties" rows={3} value={form.other_parties} onChange={(event) => update("other_parties", event.target.value)} /></div>
                  <div className="field field-span"><label htmlFor="complaint-description">Describe what happened <span className="required-mark">*</span></label><textarea id="complaint-description" minLength={30} maxLength={10000} rows={7} required value={form.description} onChange={(event) => update("description", event.target.value)} /><small className="field-hint">Include relevant dates, what occurred, and how the matter affected you. Minimum 30 characters.</small></div>
                </div>
              </>
            )}
            {step === 2 && (
              <>
                <h2 className="form-section-title">Supporting documents</h2>
                <p className="form-section-copy">Upload evidence you want the registry to consider. Files are stored locally and queued for text extraction; images and scanned PDFs use local Tesseract OCR.</p>
                <InlineNotice tone="warning">Automated malware scanning is not configured. Extraction errors are shown in your document list.</InlineNotice>
                <div className="field">
                  <label htmlFor="supporting-documents">Choose files</label>
                  <input id="supporting-documents" type="file" accept={uploadAccept} multiple onChange={selectFiles} />
                  <small className="field-hint">PDF, JPEG, PNG, TXT or DOCX; maximum 10 MB per file.</small>
                </div>
                {files.length > 0 && <ul className="selected-files">{files.map((file) => <li key={`${file.name}-${file.size}`}>{file.name}<span>{(file.size / 1024 / 1024).toFixed(2)} MB</span></li>)}</ul>}
              </>
            )}
            {step === 3 && (
              <>
                <h2 className="form-section-title">Review and declaration</h2>
                <dl className="detail-list">
                  <div><dt>Subject</dt><dd>{form.title || "Not entered"}</dd></div>
                  <div><dt>Category</dt><dd>{categoryOptions.find((item) => item.name === form.category)?.name ?? "Not selected"}</dd></div>
                  <div><dt>Advocate</dt><dd>{form.advocate_name || "Not provided"}</dd></div>
                  <div><dt>Relevant date</dt><dd>{form.incident_date || "Not provided"}</dd></div>
                  <div><dt>Amount claimed</dt><dd>{form.claimed_amount ? formatCurrency(form.claimed_amount, form.claimed_currency) : "Not provided"}</dd></div>
                </dl>
                <div className="field"><label htmlFor="description-review">Complaint description</label><textarea id="description-review" value={form.description} readOnly rows={6} /></div>
                <label className="field-check"><input type="checkbox" checked={form.declaration_accepted} onChange={(event) => update("declaration_accepted", event.target.checked)} /><span>I confirm that the information is accurate to the best of my knowledge.</span></label>
                <label className="field-check"><input type="checkbox" checked={form.privacy_accepted} onChange={(event) => update("privacy_accepted", event.target.checked)} /><span>I acknowledge the applicable privacy notice and consent to processing for complaint handling.</span></label>
              </>
            )}
            <div className="form-actions">
              {step > 0 ? <button className="button button-secondary" type="button" onClick={() => { setError(""); setStep((current) => current - 1); }}><ArrowLeft size={15} /> Back</button> : <span />}
              {step < 3 ? <button className="button button-primary" type="button" disabled={categoriesLoading || (step === 1 && categoryOptions.length === 0)} onClick={continueForm}>Continue <ArrowUpRight size={15} /></button> : <button className="button button-primary" type="submit" disabled={submitting || Boolean(createdComplaint)}>{submitting ? "Submitting…" : createdComplaint ? "Complaint submitted" : "Submit complaint"}</button>}
            </div>
          </form>
        </Panel>
      </DashboardShell>
    </ProtectedRoute>
  );
}

type Assessment = {
  id: string;
  status: string;
  provider: string;
  explanation: string;
  created_at: string;
};

type UploadedDocument = {
  id: string;
  file_name: string;
  processing_status: string;
  extraction_status: string;
  processing_error: string | null;
  character_count: number | null;
  uploaded_at: string;
};

interface ComplaintObligation {
  id: string;
  obligation_type: string;
  amount: string;
  paid: string;
  remaining: string;
  currency: string;
  status: string;
};

interface ComplaintFinancials {
  obligations: ComplaintObligation[];
  total_owed: string;
  total_paid: string;
  currency: string;
};

export function ComplainantComplaintDetailPage() {
  const params = useParams<{ id: string }>();
  const { authorizedRequest } = useAuth();
  const complaintPath = `/api/v1/complaints/${params.id}`;
  const { data: complaint, loading, error, reload } = useApiResource<ComplaintDetail>(complaintPath);
  const timeline = useApiResource<ComplaintTimelineEntry[]>(`${complaintPath}/timeline`);
  const assessment = useApiResource<Assessment | null>(`/api/v1/complaints/${params.id}/assessment`);
  const documentsResource = useApiResource<UploadedDocument[]>(`${complaintPath}/documents`);
  const financials = useApiResource<ComplaintFinancials | null>(
    complaint?.case_reference ? `${complaintPath}/financials` : null,
  );
  const [file, setFile] = useState<File | null>(null);
  const [responseText, setResponseText] = useState("");
  const [selectedRequestId, setSelectedRequestId] = useState("");
  const [actionError, setActionError] = useState("");
  const [actionMessage, setActionMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [extractedText, setExtractedText] = useState<{ id: string; text: string } | null>(null);
  const openInformationRequests = complaint?.information_requests.filter((item) => !item.resolved_at) ?? [];
  const selectedInformationRequest = openInformationRequests.find((item) => item.id === selectedRequestId)
    ?? openInformationRequests[0];

  useEffect(() => {
    if (!documentsResource.data?.some((item) => ["queued", "processing"].includes(item.extraction_status))) return;
    const timer = window.setTimeout(documentsResource.reload, 1500);
    return () => window.clearTimeout(timer);
  }, [documentsResource.data, documentsResource.reload]);

  async function uploadFile(event: FormEvent) {
    event.preventDefault();
    if (!complaint || !file) return;
    const validation = validateFile(file);
    if (validation) {
      setActionError(validation);
      return;
    }
    setBusy(true);
    setActionError("");
    setActionMessage("");
    try {
      const body = new FormData();
      body.append("file", file);
      const document = await authorizedRequest<UploadedDocument>(
        `/api/v1/complaints/${complaint.id}/documents?document_type=${encodeURIComponent("Additional supporting document")}`,
        { method: "POST", body },
      );
      documentsResource.reload();
      setFile(null);
      setActionMessage(`The document was accepted and queued for text extraction (${document.processing_status}).`);
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "The document could not be uploaded.");
    } finally {
      setBusy(false);
    }
  }

  async function viewExtractedText(documentId: string) {
    setActionError("");
    try {
      const result = await authorizedRequest<{ document_id: string; text: string }>(
        `${complaintPath}/documents/${documentId}/text`,
      );
      setExtractedText({ id: documentId, text: result.text });
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "Extracted text could not be loaded.");
    }
  }

  async function retryExtraction(documentId: string) {
    setBusy(true);
    setActionError("");
    setActionMessage("");
    try {
      await authorizedRequest(`${complaintPath}/documents/${documentId}/extract`, { method: "POST" });
      documentsResource.reload();
      setActionMessage("Text extraction was queued again.");
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "Text extraction could not be queued.");
    } finally {
      setBusy(false);
    }
  }

  async function sendResponse(event: FormEvent) {
    event.preventDefault();
    if (!complaint) return;
    setBusy(true);
    setActionError("");
    setActionMessage("");
    try {
      await authorizedRequest<{ id: string }>(`/api/v1/complaints/${complaint.id}/responses`, {
        method: "POST",
        body: JSON.stringify({
          request_id: selectedInformationRequest?.id,
          message: responseText,
        }),
      });
      setResponseText("");
      setActionMessage("Your response was recorded by TerraCase.");
      reload();
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "Your response could not be submitted.");
    } finally {
      setBusy(false);
    }
  }

  if (loading) {
    return <ProtectedRoute role="complainant"><DashboardShell title="Complaint details"><LoadingState label="Loading complaint" /></DashboardShell></ProtectedRoute>;
  }

  return (
    <ProtectedRoute role="complainant">
      <DashboardShell title={complaint?.reference ?? "Complaint details"}>
        {error || !complaint ? <ErrorState message={error ?? "Complaint not found."} onRetry={reload} /> : (
          <>
            <div className="page-intro">
              <p>Complaint record and current status. Internal registry and investigator notes are intentionally not displayed.</p>
              <Link className="button button-secondary" href="/complainant/complaints"><ArrowLeft size={15} /> Back to complaints</Link>
            </div>
            {actionError && <ErrorState message={actionError} />}
            {actionMessage && <div className="alert alert-success" role="status">{actionMessage}</div>}
            <div className="split-layout">
              <div className="content-stack">
                <Panel title={complaint.title} description={`${complaint.reference} · ${complaint.category}`}>
                  <div className="detail-summary">
                    <span><StatusBadge status={complaint.status} /></span>
                    <span className="muted-copy">Submitted {formatDate(complaint.created_at)}</span>
                  </div>
                  <p className="complaint-description">{complaint.description}</p>
                  <dl className="detail-list">
                    <div><dt>Advocate</dt><dd>{complaint.advocate_name ?? "Not provided"}</dd></div>
                    <div><dt>Law firm</dt><dd>{complaint.advocate_law_firm ?? "Not provided"}</dd></div>
                    <div><dt>Relevant date</dt><dd>{complaint.incident_date ? formatDate(complaint.incident_date) : "Not provided"}</dd></div>
                    <div><dt>Amount claimed</dt><dd>{complaint.claimed_amount ? formatCurrency(complaint.claimed_amount, complaint.claimed_currency) : "Not provided"}</dd></div>
                    <div><dt>Case reference</dt><dd>{complaint.case_reference ?? "Not registered"}</dd></div>
                    <div><dt>Last updated</dt><dd>{formatDate(complaint.updated_at)}</dd></div>
                  </dl>
                </Panel>
                <Panel title="Current progress" description="Status changes are shown without internal staff notes.">
                  <div className="progress-current">
                    <StatusBadge status={complaint.status} />
                    <span>Current recorded status</span>
                  </div>
                  {timeline.loading ? <LoadingState label="Loading status history" /> : timeline.error ? <ErrorState message={timeline.error} onRetry={timeline.reload} /> : !timeline.data?.length ? (
                    <p className="muted-copy">No status changes have been recorded yet.</p>
                  ) : (
                    <div className="activity-list">{timeline.data.map((item, index) => (
                      <div className="activity-row" key={`${item.created_at}-${index}`}>
                        <span><StatusBadge status={item.to_status} /></span>
                        <small>{formatDate(item.created_at)}</small>
                      </div>
                    ))}</div>
                  )}
                </Panel>
                <Panel title="Automated assessment" description="External assessment requires explicit approval before complaint details are sent to an AI provider.">
                  {assessment.loading ? <LoadingState label="Checking assessment" /> : assessment.error ? <ErrorState message={assessment.error} onRetry={assessment.reload} /> : assessment.data ? (
                    assessment.data.provider === "unconfigured" || assessment.data.status === "pending" ? (
                      <InlineNotice tone="warning">An assessment record exists, but automated AI review is pending or unavailable. It is not a decision on your complaint.</InlineNotice>
                    ) : <><StatusBadge status={assessment.data.status} /><p>{assessment.data.explanation}</p></>
                  ) : <EmptyState title="No assessment record" description="An assessment can be requested when an external provider is configured and processing has been approved." />}
                </Panel>
              </div>
              <div className="content-stack">
                {complaint.status === "awaiting_information" && (
                  <Panel title="Respond to an information request" description="Reply to an open request from the registry.">
                    {openInformationRequests.length === 0 ? <InlineNotice tone="warning">There are no open information requests for this complaint.</InlineNotice> : (
                      <>
                        {openInformationRequests.length > 1 && <div className="field">
                          <label htmlFor="information-request">Request being answered</label>
                          <select id="information-request" value={selectedInformationRequest?.id ?? ""} onChange={(event) => setSelectedRequestId(event.target.value)}>
                            {openInformationRequests.map((item) => <option value={item.id} key={item.id}>{formatDate(item.created_at)} — {item.message.slice(0, 80)}</option>)}
                          </select>
                        </div>}
                        {selectedInformationRequest && <div className="detail-list">
                          <p>{selectedInformationRequest.message}</p>
                          {selectedInformationRequest.required_items.length > 0 && <ul>
                            {selectedInformationRequest.required_items.map((item) => <li key={item}>{item}</li>)}
                          </ul>}
                        </div>}
                        <form onSubmit={sendResponse}>
                          <div className="field"><label htmlFor="complaint-response">Your response</label><textarea id="complaint-response" minLength={10} maxLength={5000} required rows={6} value={responseText} onChange={(event) => setResponseText(event.target.value)} /></div>
                          <button className="button button-primary" type="submit" disabled={busy || responseText.trim().length < 10 || !selectedInformationRequest}>{busy ? "Submitting…" : "Submit response"}</button>
                        </form>
                      </>
                    )}
                  </Panel>
                )}
                <Panel title="Supporting documents" description="Uploaded files are stored locally and extracted by the background worker.">
                  <form onSubmit={uploadFile}>
                    <div className="field"><label htmlFor="additional-document">Upload a document</label><input id="additional-document" type="file" accept={uploadAccept} required onChange={(event) => setFile(event.target.files?.[0] ?? null)} /><small className="field-hint">PDF, JPEG, PNG, TXT or DOCX; up to 10 MB.</small></div>
                    <button className="button button-secondary" type="submit" disabled={busy || !file}><Upload size={15} /> {busy ? "Uploading…" : "Upload document"}</button>
                  </form>
                  {documentsResource.loading ? <LoadingState label="Loading your documents" /> : documentsResource.error ? <ErrorState message={documentsResource.error} onRetry={documentsResource.reload} /> : !documentsResource.data?.length ? <EmptyState title="No documents attached" description="Files uploaded for this complaint will appear here." /> : (
                    <div className="file-list">{documentsResource.data.map((item) => (
                      <div className="file-row" key={item.id}>
                        <span className="file-row-main"><FileText size={16} /><span><strong>{item.file_name}</strong><small>{formatDate(item.uploaded_at)} · {humanize(item.processing_status)} · extraction {humanize(item.extraction_status)}</small>{item.character_count !== null && <small>{item.character_count.toLocaleString()} extracted characters</small>}</span></span>
                        {item.extraction_status === "completed" ? <button className="text-button" type="button" onClick={() => viewExtractedText(item.id)}>View text</button> : item.extraction_status === "failed" ? <button className="text-button" type="button" disabled={busy} onClick={() => retryExtraction(item.id)}>Retry extraction</button> : null}
                        {item.processing_error && <small className="field-hint">{item.processing_error}</small>}
                      </div>
                    ))}</div>
                  )}
                  {extractedText && <pre className="briefing-item preserve-lines">{extractedText.text || "No text could be extracted from this document."}</pre>}
                </Panel>
                {complaint.case_reference && (
                  <Panel title="Financial summary" description="Settlement obligations and recorded payments for your case.">
                    {financials.loading ? <LoadingState label="Loading financials" /> : financials.error ? <ErrorState message={financials.error} onRetry={financials.reload} /> : !financials.data?.obligations?.length ? (
                      <EmptyState title="No financial obligations" description="Any settlement obligations recorded against your case will appear here." />
                    ) : (
                      <>
                        <div className="detail-list">
                          <div><dt>Total owed</dt><dd>{formatCurrency(financials.data.total_owed, financials.data.currency)}</dd></div>
                          <div><dt>Total paid</dt><dd>{formatCurrency(financials.data.total_paid, financials.data.currency)}</dd></div>
                        </div>
                        <div className="file-list">{financials.data.obligations.map((item) => (
                          <div className="file-row" key={item.id}>
                            <span className="file-row-main">
                              <span>
                                <strong>{humanize(item.obligation_type)}</strong>
                                <small>Amount {formatCurrency(item.amount, item.currency)} · Paid {formatCurrency(item.paid, item.currency)} · Remaining {formatCurrency(item.remaining, item.currency)}</small>
                              </span>
                            </span>
                            <StatusBadge status={item.status} />
                          </div>
                        ))}</div>
                      </>
                    )}
                  </Panel>
                )}
                <Panel title="Confidentiality">
                  <p className="muted-copy">Only information returned for your account is shown. Registry review notes and investigator materials are excluded from this page.</p>
                </Panel>
              </div>
            </div>
          </>
        )}
      </DashboardShell>
    </ProtectedRoute>
  );
}

function validateFile(file: File): string {
  if (file.size > maximumUploadBytes) return `${file.name} exceeds the 10 MB limit.`;
  const supported = [
    "application/pdf",
    "image/jpeg",
    "image/png",
    "text/plain",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  ];
  return supported.includes(file.type) ? "" : `${file.name} is not a supported file type.`;
}
