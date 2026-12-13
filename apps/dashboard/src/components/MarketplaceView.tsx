import { useEffect, useState } from "react";
import { api } from "../services/api";
import type { MarketplaceSummary } from "../types";

function fmtMoney(cents: number, currency: string): string {
  return `${(cents / 100).toFixed(2)} ${currency}`;
}

function fmtAsk(cents: number | null, currency: string): string {
  return cents === null ? "—" : fmtMoney(cents, currency);
}

export default function MarketplaceView({ refreshTick }: { refreshTick: number }) {
  const [summary, setSummary] = useState<MarketplaceSummary | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    api
      .marketplaceSummary()
      .then((s) => {
        if (!alive) return;
        setSummary(s);
        setError(null);
      })
      .catch((e) => alive && setError(String(e)));
    return () => {
      alive = false;
    };
  }, [refreshTick]);

  if (error) return <p className="error">Coordinator unreachable: {error}</p>;
  if (!summary) return <p>Loading…</p>;

  const { settlement, demand } = summary;
  return (
    <section>
      <div className="statgrid">
        <div className="stat">
          <span>Two-sided market</span>
          <strong>{summary.two_sided ? "Yes" : "No"}</strong>
          <small>online supply + submitted jobs</small>
        </div>
        <div className="stat">
          <span>Market clears</span>
          <strong>{summary.market_clears ? "Yes" : "No"}</strong>
          <small>an affordable supplier per priced workload</small>
        </div>
        <div className="stat">
          <span>Workers online</span>
          <strong>
            {summary.workers_online}/{summary.workers_total}
          </strong>
        </div>
        <div className="stat">
          <span>Network fee</span>
          <strong>{summary.network_fee_percent}%</strong>
          <small>default when no ask is published</small>
        </div>
      </div>

      <article className="card">
        <header>
          <strong>Supply — contributor asks vs customer prices</strong>
        </header>
        <table cellPadding={6}>
          <thead>
            <tr>
              <th align="left">Workload</th>
              <th align="right">Demand price</th>
              <th align="right">Default ask</th>
              <th align="right">Suppliers</th>
              <th align="right">Explicit offers</th>
              <th align="right">Lowest ask</th>
              <th align="right">Highest ask</th>
            </tr>
          </thead>
          <tbody>
            {summary.supply.map((s) => (
              <tr key={s.workload_type}>
                <td>{s.workload_type}</td>
                <td align="right">{fmtMoney(s.demand_price_cents, summary.currency)}</td>
                <td align="right">{fmtMoney(s.default_ask_cents, summary.currency)}</td>
                <td align="right">{s.suppliers}</td>
                <td align="right">{s.explicit_offers}</td>
                <td align="right">{fmtAsk(s.lowest_ask_cents, summary.currency)}</td>
                <td align="right">{fmtAsk(s.highest_ask_cents, summary.currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="fineprint" style={{ color: "#555", fontSize: 12 }}>
          Workers without an explicit offer accept the default ask. Paid work is
          only matched when the ask fits the job's frozen unit price.
        </p>
      </article>

      <div className="statgrid">
        <div className="stat">
          <span>Jobs</span>
          <strong>{demand.jobs}</strong>
          <small>{JSON.stringify(demand.by_status)}</small>
        </div>
        <div className="stat">
          <span>Paid jobs</span>
          <strong>{demand.paid_jobs}</strong>
        </div>
        <div className="stat">
          <span>Queued paid units</span>
          <strong>{demand.queued_paid_units}</strong>
          <small>{JSON.stringify(demand.queued_by_workload)}</small>
        </div>
      </div>

      <article className="card">
        <header>
          <strong>Settlement (simulated money)</strong>
        </header>
        <div className="statgrid">
          <div className="stat">
            <span>Charged</span>
            <strong>{fmtMoney(settlement.charged_cents, summary.currency)}</strong>
          </div>
          <div className="stat">
            <span>Contributors</span>
            <strong>{fmtMoney(settlement.contributor_cents, summary.currency)}</strong>
            <small>paid at the accepted ask</small>
          </div>
          <div className="stat">
            <span>Network</span>
            <strong>{fmtMoney(settlement.network_cents, summary.currency)}</strong>
            <small>fee + spread above the ask</small>
          </div>
          <div className="stat">
            <span>Unallocated</span>
            <strong>{fmtMoney(settlement.unallocated_cents, summary.currency)}</strong>
            <small>e.g. voided after a verification overturn</small>
          </div>
        </div>
      </article>
    </section>
  );
}
