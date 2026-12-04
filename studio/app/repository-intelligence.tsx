"use client";

import { useMemo, useState } from "react";
import type { ReactNode } from "react";

type Location = { path: string; line?: number; column?: number; source_sha256?: string };
type Claim = { name: string; evidence: Location & { field: string }; target?: string };
type Project = {
  root: string; status: string; kinds: string[]; evidence: Claim["evidence"][];
  languages: Claim[]; frameworks: Claim[]; tools: Claim[]; scripts: Claim[]; build_targets: Claim[];
  entry_points: Claim[]; packages: Claim[]; test_conventions: Claim[];
};
type Symbol = { name: string; type: string; start_line: number; start_column: number; parent?: string; symbol_id?: string };
type ModuleEdge = { from: string; to?: string; kind: string; resolution: string; evidence: Location;
  type_only?: boolean; specifiers?: { name: string | null; alias: string | null; type_only?: boolean }[];
  config_evidence?: Location };
type CallEdge = { caller_id: string | null; callee_id?: string; resolution: string; evidence: Location };
type TestCase = { name?: string; kind: string; line: number; column: number };
type TestFile = { path: string; language: string; status: string; reason?: string; case_status?: string;
  cases: TestCase[]; evidence?: Location;
  sources: { path: string; module_trace?: number[]; call_trace?: number[]; symbol_id?: string }[] };
type Document = { path: string; kind: string; status: string; reason?: string; source_sha256?: string;
  sections: { line: number; level: number; topic: string }[] };
type AnalysisResult = {
  schema_version: number;
  reason?: string;
  coverage: { status: string; counts: Record<string, number>; omitted_detail_entries: number };
  scope?: { kind: string; path?: string };
  inventory: { files: { path: string; analysis_status: string; analysis_reason?: string; language?: string }[] };
  files: { path: string; source_sha256?: string; parse_status: string; symbols?: Symbol[] }[];
  project_intelligence?: { status: string; projects: Project[];
    workspaces: { root: string; members: string[]; status: string; evidence: Location }[];
    metadata: ({ status: string; unresolved?: string[] } & Location)[] };
  relationship_graph?: { status: string; reason?: string; module_edges: ModuleEdge[]; call_edges: CallEdge[];
    export_edges: { from: string; to?: string; symbol_id?: string; name: string; resolution: string; evidence: Location }[];
    reverse: { callers: Record<string, number[]>; dependents: Record<string, number[]> } };
  localization?: { path?: string; symbol: string; line?: number; kind?: string }[];
  defect_localization?: { status: string; reason?: string; candidates: {
    path: string; symbol: string; start_line: number; confidence: string; reasoning?: string;
  }[] };
  repository_context?: { reason?: string;
    test_discovery: { status: string; tests: TestFile[]; omitted: number | null; source_to_tests: Record<string, number[]> };
    documentation: { status: string; documents: Document[]; omitted: number | null } };
  provenance?: { session_id: string; target_id: string; base_commit_sha: string; report_sha256: string };
};
export type RepositoryAnalysis = { session_id: string; base_commit_sha: string; status: string; result: AnalysisResult | null };
type SourceTarget = { repository: string; base_commit_sha: string };

const label = (value: string) => value.toLowerCase().replaceAll("_", " ");
const pageSize = 20;

function Source({ target, at }: { target: SourceTarget; at: Location }) {
  const text = `${at.path}${at.line ? `:${at.line}${at.column ? `:${at.column}` : ""}` : ""}`;
  const parts = at.path.split("/");
  if (!/^[\w.-]+\/[\w.-]+$/.test(target.repository) || !/^[a-f\d]{40}$/i.test(target.base_commit_sha)
      || parts.some((part) => part === ".." || part === "." || !part)) return <code>{text}</code>;
  const path = parts.map(encodeURIComponent).join("/");
  const href = `https://github.com/${target.repository}/blob/${target.base_commit_sha}/${path}${at.line ? `#L${at.line}` : ""}`;
  return <a className="mono" href={href} target="_blank" rel="noreferrer" title={at.source_sha256 || undefined}>{text}</a>;
}

function Rows<T>({ items, caption, render, empty = "No entries recorded in this scope." }: {
  items: readonly T[]; caption: string; render: (item: T, index: number) => ReactNode; empty?: string;
}) {
  const [page, setPage] = useState(0);
  if (!items.length) return <p>{empty}</p>;
  const start = Math.min(page, Math.ceil(items.length / pageSize) - 1) * pageSize;
  return <>
    <ol className="intel-list" aria-label={caption} start={start + 1}>
      {items.slice(start, start + pageSize).map((item, index) => <li key={start + index}>{render(item, start + index)}</li>)}
    </ol>
    {items.length > pageSize && <div className="intel-pages">
      <button type="button" className="secondary" disabled={start === 0} onClick={() => setPage(start / pageSize - 1)}>Previous</button>
      <span>{start + 1}–{Math.min(start + pageSize, items.length)} of {items.length}</span>
      <button type="button" className="secondary" disabled={start + pageSize >= items.length} onClick={() => setPage(start / pageSize + 1)}>Next</button>
    </div>}
  </>;
}

function Group({ title, status, children }: { title: string; status?: string; children: ReactNode }) {
  return <details className="intel-group"><summary>{title}{status && <span className="tag">{label(status)}</span>}</summary>
    <div className="intel-content">{children}</div>
  </details>;
}

const claimGroups = [
  ["Languages", "languages"], ["Frameworks", "frameworks"], ["Tools", "tools"], ["Packages", "packages"],
  ["Build targets", "build_targets"], ["Entry points", "entry_points"], ["Scripts", "scripts"], ["Test conventions", "test_conventions"],
] as const;

function ReportView({ result, target }: { result: AnalysisResult; target: SourceTarget }) {
  const { coverage, project_intelligence: projects, relationship_graph: graph, repository_context: context } = result;
  const [query, setQuery] = useState("");
  const [sourceQuery, setSourceQuery] = useState("");
  const symbols = useMemo(() => result.files.filter((file) => file.parse_status === "ok").flatMap((file) =>
    (file.symbols ?? []).map((symbol) => ({ ...symbol, path: file.path, source_sha256: file.source_sha256 }))), [result.files]);
  const names = useMemo(() => new Map(symbols.flatMap((symbol) => symbol.symbol_id ? [[symbol.symbol_id, symbol] as const] : [])), [symbols]);
  const needle = query.trim().toLowerCase();
  const matches = needle ? symbols.filter((symbol) => `${symbol.name} ${symbol.path}`.toLowerCase().includes(needle)) : symbols;
  const sourceNeedle = sourceQuery.trim().toLowerCase();
  const testLookup = Object.entries(context?.test_discovery.source_to_tests ?? {}).filter(([path]) => path.toLowerCase().includes(sourceNeedle));
  const functionName = (id: string | null | undefined) => {
    const item = id ? names.get(id) : undefined;
    return item ? `${item.name} (${item.path}:${item.start_line})` : "Unresolved target";
  };
  const moduleEdge = (edge: ModuleEdge) => <>
    <strong>{edge.from} → {edge.to ?? "Unresolved module"}</strong>
    <span>{label(edge.kind)} · {label(edge.resolution)}{edge.type_only ? " · type only" : ""}</span>
    {edge.specifiers?.some((item) => item.type_only) && <span>Type-only bindings: {edge.specifiers.filter((item) => item.type_only)
      .map((item) => item.alias ?? item.name).filter(Boolean).join(", ")}</span>}
    <Source target={target} at={edge.evidence} />{edge.config_evidence && <Source target={target} at={edge.config_evidence} />}
  </>;
  const callEdge = (edge: CallEdge) => <>
    <strong>{edge.caller_id ? functionName(edge.caller_id) : "Call site without a named caller"} → {functionName(edge.callee_id)}</strong>
    <span>{label(edge.resolution)}</span><Source target={target} at={edge.evidence} />
  </>;
  return <div className="intel-body">
    <p className="mono">{result.scope?.kind === "pinned_file" ? `Pinned file · ${result.scope.path}` : "Authorized snapshot"}
      {` · report v${result.schema_version}`}</p>
    <dl className="intel-coverage" aria-label="Analysis coverage">
      <div><dt>AST coverage</dt><dd>{label(coverage.status)}</dd></div>
      {Object.entries(coverage.counts).map(([kind, count]) => <div key={kind}><dt>{label(kind)}</dt><dd>{count}</dd></div>)}
    </dl>
    {coverage.omitted_detail_entries > 0 && <p>{coverage.omitted_detail_entries} file details were omitted.</p>}
    {result.reason && <p>{label(result.reason)}</p>}
    <Group title="Project structure" status={projects?.status ?? "unavailable"}>
      <Rows caption="Detected projects" items={projects?.projects ?? []} render={(project) => <>
        <strong>{project.root === "." ? "Repository root" : project.root}</strong>
        <span>{project.kinds.map(label).join(", ") || label(project.status)}</span>
        {project.evidence.map((item) => <Source key={`${item.path}/${item.field}`} target={target} at={item} />)}
        <dl>{claimGroups.map(([heading, field]) => project[field].length > 0 && <div key={field}>
          <dt>{heading}</dt><dd>{project[field].map((item, index) => <span className="intel-claim" key={index}>
            {item.name}{item.target && ` → ${item.target}`} · <Source target={target} at={item.evidence} />
          </span>)}</dd></div>)}</dl>
      </>} />
      {!!projects?.workspaces.length && <Rows caption="Monorepo workspaces" items={projects.workspaces} render={(item) => <>
        <strong>Workspace {item.root}</strong><span>{label(item.status)} · {item.members.join(", ") || "No resolved members"}</span>
        <Source target={target} at={item.evidence} /></>} />}
      {!!projects?.metadata.length && <><h4>Manifest analysis</h4><Rows caption="Manifest analysis" items={projects.metadata} render={(item) => <>
        <Source target={target} at={item} /><span>{[item.status, ...(item.unresolved ?? [])].map(label).join(" · ")}</span></>} /></>}
      <h4>AST file coverage</h4>
      <Rows caption="AST file coverage" items={result.inventory.files} render={(file) => <>
        <Source target={target} at={file} /><span>{label(file.analysis_status)}
          {file.analysis_reason && ` · ${file.analysis_reason === "out_of_scope" ? "outside AST scope" : label(file.analysis_reason)}`}
          {file.language && ` · ${file.language}`}</span></>} />
    </Group>
    <Group title={`Symbols (${symbols.length})`}>
      <label htmlFor="intelligence-symbol-search">Find a symbol or file</label>
      <input id="intelligence-symbol-search" value={query} onChange={(event) => setQuery(event.target.value)} />
      <Rows key={needle} caption="Symbols" items={matches} render={(symbol) => <>
        <strong>{symbol.parent && `${symbol.parent} · `}{symbol.name}</strong><span>{label(symbol.type)}</span>
        <Source target={target} at={{ ...symbol, line: symbol.start_line, column: symbol.start_column }} />
        {symbol.symbol_id && graph && <span>{graph.reverse.callers[symbol.symbol_id]?.length ?? 0} recorded caller sites</span>}
      </>} />
    </Group>
    {(result.defect_localization || !!result.localization?.length) && <Group title="Localization candidates"
      status={result.defect_localization?.status}>
      {result.defect_localization?.reason && <p>{label(result.defect_localization.reason)}</p>}
      {result.defect_localization ? <Rows caption="Ranked candidates" items={result.defect_localization.candidates} render={(item) => <>
        <strong>{item.symbol}</strong><span>{label(item.confidence)} confidence</span>
        <Source target={target} at={{ path: item.path, line: item.start_line }} />
        {item.reasoning && <span>{item.reasoning}</span>}
      </>} /> : <Rows caption="Symbol candidates" items={result.localization ?? []} render={(item) => <>
        <strong>{item.symbol}</strong>{item.path && <Source target={target} at={{ path: item.path, line: item.line }} />}
      </>} />}
    </Group>}
    <Group title="Module dependencies" status={graph ? `collection ${graph.status}` : "unavailable"}>
      {graph?.reason && <p>{label(graph.reason)}</p>}
      {graph && <p>{graph.module_edges.filter((edge) => edge.resolution !== "resolved").length} unresolved of {graph.module_edges.length} recorded edges.</p>}
      <Rows caption="Module dependencies" items={graph?.module_edges ?? []} render={moduleEdge} />
      {!!graph?.export_edges.length && <Rows caption="Exports" items={graph.export_edges} render={(edge) => <>
        <strong>{edge.name} → {edge.to ?? (edge.symbol_id ? functionName(edge.symbol_id) : "Unresolved export")}</strong>
        <span>{label(edge.resolution)}</span><Source target={target} at={edge.evidence} /></>} />}
      {graph && Object.keys(graph.reverse.dependents).length > 0 && <Rows caption="Reverse module navigation"
        items={Object.entries(graph.reverse.dependents)} render={([path, indexes]) => <>
          <strong>{path}</strong><span>{indexes.length} recorded incoming edges</span>
          {indexes.slice(0, pageSize).map((index) => <Source key={index} target={target} at={graph.module_edges[index].evidence} />)}
          {indexes.length > pageSize && <span>More incoming edges are listed above by source file.</span>}
        </>} />}
    </Group>
    <Group title="Function calls" status={graph ? `collection ${graph.status}` : "unavailable"}>
      {graph && <p>{graph.call_edges.filter((edge) => edge.resolution !== "resolved").length} unresolved of {graph.call_edges.length} recorded call sites.</p>}
      <Rows caption="Function calls" items={graph?.call_edges ?? []} render={callEdge} />
    </Group>
    <Group title="Tests and source mappings" status={context?.test_discovery.status ?? "unavailable"}>
      <p>Static discovery is advisory. The execution profile determines required tests.</p>
      {context?.reason && <p>{label(context.reason)}</p>}
      {!!context?.test_discovery.omitted && <p>{context.test_discovery.omitted} test files were omitted by the report limit.</p>}
      {!!Object.keys(context?.test_discovery.source_to_tests ?? {}).length && <>
        <label htmlFor="intelligence-source-search">Find mapped tests by source file</label>
        <input id="intelligence-source-search" value={sourceQuery} onChange={(event) => setSourceQuery(event.target.value)} />
        <Rows key={sourceNeedle} caption="Source-to-test lookup" items={testLookup} render={([path, indexes]) => <>
          <strong>{path}</strong>{indexes.map((index) => {
            const test = context?.test_discovery.tests[index];
            return test && <Source key={index} target={target} at={test.evidence ?? test} />;
          })}</>} />
      </>}
      <Rows caption="Discovered tests" items={context?.test_discovery.tests ?? []} render={(test) => <>
        <strong>{test.path}</strong><span>{test.language} · {label(test.status)}
          {test.case_status && ` · ${label(test.case_status)}`}{test.reason && ` · ${label(test.reason)}`}</span>
        {test.evidence && <Source target={target} at={test.evidence} />}
        {test.cases.map((item, index) => <span key={index}>{item.name ?? label(item.kind)} · <Source target={target}
          at={{ path: test.path, line: item.line, column: item.column, source_sha256: test.evidence?.source_sha256 }} /></span>)}
        {test.sources.length > 0 && <Rows caption={`Sources mapped from ${test.path}`} items={test.sources} render={(source) => <>
          <strong>{source.path}</strong>{source.symbol_id && <span>{functionName(source.symbol_id)}</span>}
          {source.module_trace && <span>Module trace {source.module_trace.map((index) => {
            const edge = graph?.module_edges[index];
            return edge && <span className="intel-claim" key={index}><Source target={target} at={edge.evidence} /> → {edge.to}{edge.type_only && " · type only"}</span>;
          })}</span>}
          {source.call_trace && <span>Call trace {source.call_trace.map((index) => {
            const edge = graph?.call_edges[index];
            return edge && <span className="intel-claim" key={index}><Source target={target} at={edge.evidence} /> → {functionName(edge.callee_id)}</span>;
          })}</span>}
        </>} />}
      </>} />
    </Group>
    <Group title="Documentation" status={context?.documentation.status ?? "unavailable"}>
      {!!context?.documentation.omitted && <p>{context.documentation.omitted} documents were omitted by the report limit.</p>}
      <Rows caption="Documentation sources" items={context?.documentation.documents ?? []} render={(doc) => <>
        <strong>{label(doc.kind)}</strong><Source target={target} at={doc} />
        <span>{label(doc.status)}{doc.reason && ` · ${label(doc.reason)}`}</span>
        {doc.sections.map((section) => <span key={section.line}>{label(section.topic)} · <Source target={target}
          at={{ path: doc.path, line: section.line, source_sha256: doc.source_sha256 }} /></span>)}
      </>} />
    </Group>
    <p>Repository code, scripts, and documentation instructions are read as data. Dynamic dispatch and unsupported configurations can leave gaps in static analysis.</p>
  </div>;
}

export function RepositoryIntelligence({ analysis, target, mismatch }: {
  analysis?: RepositoryAnalysis | null; target: SourceTarget; mismatch: boolean;
}) {
  return <section className="panel intelligence" aria-labelledby="intelligence-title">
    <div className="panel-head"><h2 id="intelligence-title">Repository intelligence</h2>
      {analysis && <span className="tag">{label(analysis.status)}</span>}</div>
    {mismatch ? <p className="error" role="alert">Analysis evidence did not match this session and pinned commit.</p> :
      analysis?.result ? <ReportView result={analysis.result} target={target} /> :
      <p className="notice">{analysis ? "Repository analysis has no report yet." : "No repository analysis was recorded for this session."}</p>}
  </section>;
}
