import { useEffect, useState } from "react";
import ContributorView from "./components/ContributorView";
import MarketplaceView from "./components/MarketplaceView";
import MyNodeView from "./components/MyNodeView";
import NetworkView from "./components/NetworkView";
import { OPERATOR_TOKEN_KEY } from "./services/api";

type Tab = "mynode" | "workers" | "network" | "marketplace";

export default function App() {
  const [tab, setTab] = useState<Tab>("mynode");
  const [tick, setTick] = useState(0);
  const [operatorToken, setOperatorToken] = useState(
    () => localStorage.getItem(OPERATOR_TOKEN_KEY) ?? "",
  );

  useEffect(() => {
    const timer = setInterval(() => setTick((t) => t + 1), 5000);
    return () => clearInterval(timer);
  }, []);

  return (
    <main style={{ fontFamily: "system-ui", padding: 24, maxWidth: 1100, margin: "0 auto" }}>
      <h1>CommunityCompute Dashboard</h1>
      <nav>
        <button disabled={tab === "mynode"} onClick={() => setTab("mynode")}>
          My node
        </button>{" "}
        <button disabled={tab === "workers"} onClick={() => setTab("workers")}>
          Workers
        </button>{" "}
        <button disabled={tab === "network"} onClick={() => setTab("network")}>
          Network
        </button>{" "}
        <button disabled={tab === "marketplace"} onClick={() => setTab("marketplace")}>
          Marketplace
        </button>{" "}
        <input
          type="password"
          placeholder="operator token (if required)"
          value={operatorToken}
          onChange={(e) => {
            const value = e.target.value;
            setOperatorToken(value);
            if (value) localStorage.setItem(OPERATOR_TOKEN_KEY, value);
            else localStorage.removeItem(OPERATOR_TOKEN_KEY);
          }}
          style={{ marginLeft: 12 }}
        />
      </nav>
      <hr />
      {tab === "mynode" && <MyNodeView refreshTick={tick} />}
      {tab === "workers" && <ContributorView refreshTick={tick} />}
      {tab === "network" && <NetworkView refreshTick={tick} />}
      {tab === "marketplace" && <MarketplaceView refreshTick={tick} />}
      <style>{`
        .card { border: 1px solid #ccc; border-radius: 8px; padding: 12px 16px; margin: 12px 0; }
        .card header { display: flex; gap: 12px; align-items: center; }
        .pill { color: #fff; padding: 2px 10px; border-radius: 999px; font-size: 12px; }
        .card dl div { display: flex; gap: 8px; margin: 4px 0; }
        .card dt { min-width: 120px; font-weight: 600; }
        .error { color: #b71c1c; }
        .statgrid { display: flex; gap: 12px; flex-wrap: wrap; }
        .stat { border: 1px solid #ccc; border-radius: 8px; padding: 8px 14px; min-width: 120px; }
        .stat span { display: block; font-size: 12px; color: #555; }
        .stat small { display: block; font-size: 11px; color: #777; }
        .bar { height: 8px; background: #eee; border-radius: 4px; margin: 4px 0; max-width: 400px; }
        .fill { height: 100%; background: #2e7d32; border-radius: 4px; }
      `}</style>
    </main>
  );
}
