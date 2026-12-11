import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowDown, ArrowLeft, Download } from "lucide-react";
import { request, download } from "../api.js";
import { Loading, ErrorState } from "../components/Feedback.jsx";

export default function Compare({ revision, notify }) {
  const [params] = useSearchParams();
  const idsText = params.get("ids") || "";
  const [comparison, setComparison] = useState(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const [activeDiscrepancy, setActiveDiscrepancy] = useState(-1);
  const tableRef = useRef(null);
  const discrepancyRows = comparison?.rows.reduce((indices, row, index) => {
    if (row.some((entry) => entry?.missing || entry?.reordered)) indices.push(index);
    return indices;
  }, []) || [];
  useEffect(() => {
    const controller = new AbortController();
    setComparison(null);
    setError("");
    setActiveDiscrepancy(-1);
    const ids = [...new Set(idsText.split(",").filter(Boolean))];
    if (ids.length < 2) {
      setError("Select at least two scenarios from the workspace to compare.");
      return () => controller.abort();
    }
    request(`/comparisons?ids=${encodeURIComponent(ids.join(","))}`, { signal: controller.signal })
      .then(setComparison)
      .catch((err) => { if (err.name !== "AbortError") setError(err.message); });
    return () => controller.abort();
  }, [idsText, revision, retry]);
  function nextDiscrepancy() {
    if (!discrepancyRows.length) return;
    const next = (activeDiscrepancy + 1) % discrepancyRows.length;
    setActiveDiscrepancy(next);
    const row = tableRef.current.tBodies[0].rows[discrepancyRows[next]];
    row.querySelector(".comparison-missing, .comparison-reordered").scrollIntoView({
      block: "center",
      inline: "nearest",
    });
  }
  async function exportReport() {
    setBusy(true);
    try {
      const timestamp = new Date().toISOString().slice(2, 16).replace(/[-:]/g, "").replace("T", "_");
      await download(`/comparisons/export?ids=${encodeURIComponent(idsText)}`, `config_comp_${timestamp}.xlsx`, true);
    } catch (err) {
      notify(err.message, "error");
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Link className="back-link" to="/"><ArrowLeft size={16} /> Back to scenarios</Link>
      <header className="page-heading">
        <div><h1>Compare configurations</h1></div>
        <button className="button primary" disabled={!comparison || busy} onClick={exportReport}>
          <Download size={17} /> {busy ? "Preparing…" : "Export Excel"}
        </button>
      </header>
      {error ? <ErrorState message={error} onRetry={() => setRetry(retry + 1)} /> : !comparison ? (
        <Loading label="Comparing configurations…" />
      ) : (
        <>
          <div className="section-heading"><div>
            <h2>Configuration input files</h2>
            <p>File paths retain their order in each configuration. <mark className="comparison-missing">Yellow</mark> indicates a path missing from at least one configuration.</p>
            <p><mark className="comparison-reordered">Green</mark> indicates a path present in every configuration that appears on different rows because its order differs.</p>
          </div></div>
          <div className="comparison-navigation">
            <button className="button secondary" disabled={!discrepancyRows.length} onClick={nextDiscrepancy}>
              <ArrowDown size={17} /> Next discrepancy
            </button>
            <span role="status">
              {discrepancyRows.length === 0 ? "No discrepancies" : activeDiscrepancy < 0
                ? `${discrepancyRows.length} discrepant ${discrepancyRows.length === 1 ? "row" : "rows"}`
                : `Discrepancy ${activeDiscrepancy + 1} of ${discrepancyRows.length}`}
            </span>
          </div>
          <div className="table-card"><div className="table-scroll" tabIndex={0}>
            <table className="configuration-comparison" ref={tableRef}>
              <caption className="sr-only">Ordered input file paths by configuration</caption>
              <thead><tr>{comparison.scenarios.map((scenario) => (
                <th key={scenario.id}><Link to={`/scenarios/${encodeURIComponent(scenario.id)}`}>{scenario.scenario_name}</Link> (ID {scenario.id})</th>
              ))}</tr></thead>
              <tbody>{comparison.rows.map((row, rowIndex) => (
                <tr key={rowIndex} aria-current={rowIndex === discrepancyRows[activeDiscrepancy] ? "true" : undefined}>{row.map((entry, index) => (
                  <td key={comparison.scenarios[index].id} className={entry?.missing ? "comparison-missing" : entry?.reordered ? "comparison-reordered" : ""}>
                    {entry && <><span className="mono-cell">{entry.path}</span>{entry.missing && <span className="sr-only"> (missing from another configuration)</span>}{entry.reordered && <span className="sr-only"> (shared, in a different position)</span>}</>}
                  </td>
                ))}</tr>
              ))}</tbody>
            </table>
            {!comparison.rows.length && <div className="state-panel compact"><h3>No input files in these configurations.</h3></div>}
          </div></div>
        </>
      )}
    </>
  );
}
