import { useState } from "react";
import {
  Badge,
  Combobox,
  DateRangeInput,
  SearchInput,
  Segmented,
  Select,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
  TableScrollPane,
  TableSortHeader,
  Tabs,
  type DateRange,
} from "@y/ui";
import {
  BarTrend,
  ChartCard,
  ChartTooltip,
  LineTrend,
  ProportionChart,
  SeriesLegend,
  type ChartColors,
} from "@y/ui/charts";

/**
 * Host consumption fixture for @y/ui (todo 3657, extended 0.2.0 in
 * todo 3666, Combobox in 0.3.0, freeText in 0.4.0 / todo 3695, controls and
 * charts in 0.7.0 / todo 5275). Not mounted by any route.
 * Exists so the host Vite/Tailwind build actually resolves the package and
 * emits utilities that live only inside dist (uppercase, tracking-wide,
 * tabular-nums, the Badge tone colors, the align="center" Table cells, the
 * Combobox popup: shadow-float, z-30, max-h-48, overflow-y-auto, plus the
 * Tabs/Segmented/SearchInput/TableScrollPane and chart module utilities).
 */
const ROWS = [
  { route: "GET /api/todo", p95: 412, requests: 1804, tone: "success" as const, active: true },
  { route: "GET /api/chat/messages", p95: 266, requests: 9201, tone: "warning" as const, active: false },
];

const ENVIRONMENT_OPTIONS = [
  { value: "prod", label: "Production" },
  { value: "staging", label: "Staging" },
];

const MODEL_OPTIONS = [
  { value: "", label: "All models" },
  { value: "claude-opus", label: "claude-opus" },
  { value: "claude-sonnet", label: "claude-sonnet" },
];

const TAB_ITEMS = [
  { id: "controls", label: "Controls", count: 2 },
  { id: "charts", label: "Charts" },
];

const GRANULARITY_OPTIONS = [
  ["daily", "Daily"],
  ["weekly", "Weekly"],
] as const;

const CHART_COLORS: ChartColors = {
  base0: "#657b83",
  base1: "#586e75",
  base01: "#93a1a1",
  base02: "#eee8d5",
  base03: "#fdf6e3",
};

const PALETTE = { blue: "#268bd2", violet: "#6c71c4", green: "#859900" };

const CHART_ROWS = [
  { period: "W1", rss: 12, browser: 8, value: 20, at100: 100 },
  { period: "W2", rss: 16, browser: 9, value: 28, at100: 100 },
  { period: "W3", rss: 14, browser: 11, value: 31, at100: 100 },
];

const PROPORTION_ROWS = [
  { id: "rss", label: "RSS", value: 42, color: PALETTE.blue },
  { id: "browser", label: "Browser", value: 26, color: PALETTE.violet },
  { id: "other", label: "Other", value: 12, color: PALETTE.green },
];

export function DesignTableFixture() {
  const [environment, setEnvironment] = useState("prod");
  const [model, setModel] = useState("");
  const [query, setQuery] = useState("claude");
  const [search, setSearch] = useState("");
  const [range, setRange] = useState<DateRange>({ from: "", to: "2026-09-24" });
  const [tab, setTab] = useState("controls");
  const [granularity, setGranularity] = useState<"daily" | "weekly">("daily");
  const [activeSeries, setActiveSeries] = useState<string | null>(null);

  return (
    <div className="grid gap-3">
      <Tabs ariaLabel="Design fixture sections" value={tab} onChange={setTab} items={TAB_ITEMS} />
      <TableScrollPane innerClassName="max-h-48">
        <Table>
          <caption className="sr-only">Design table fixture</caption>
          <TableHead>
            <TableRow>
              <TableSortHeader direction="desc" onSort={() => {}}>
                Route
              </TableSortHeader>
              <TableHeaderCell align="right">p95</TableHeaderCell>
              <TableHeaderCell align="right">Requests</TableHeaderCell>
              <TableHeaderCell align="center">Active</TableHeaderCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {ROWS.map((row) => (
              <TableRow key={row.route}>
                <TableCell>
                  {row.route} <Badge tone={row.tone}>{row.tone}</Badge>
                </TableCell>
                <TableCell align="right">{row.p95}</TableCell>
                <TableCell align="right">{row.requests}</TableCell>
                <TableCell align="center">{row.active ? "yes" : "no"}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableScrollPane>
      <Segmented
        ariaLabel="Granularity"
        value={granularity}
        onChange={setGranularity}
        options={GRANULARITY_OPTIONS}
      />
      <SearchInput
        className="y-field rounded px-2 py-1 text-xs text-sol-base0"
        value={search}
        onChange={(event) => setSearch(event.target.value)}
        placeholder="Search models"
      />
      <Select
        label="Environment"
        value={environment}
        options={ENVIRONMENT_OPTIONS}
        onValueChange={setEnvironment}
        error="Unreachable"
        className="aria-invalid:border-sol-red"
      />
      <Combobox
        label="Model"
        value={model}
        options={MODEL_OPTIONS}
        onValueChange={setModel}
        placeholder="Search models"
      />
      <Combobox
        label="Filter models"
        freeText
        value={query}
        options={MODEL_OPTIONS}
        onValueChange={setQuery}
        placeholder="Search models"
      />
      <DateRangeInput value={range} onChange={setRange} onApply={() => {}} max="2026-09-24" />
      <ChartCard title="Model share">
        <ProportionChart colors={CHART_COLORS} data={PROPORTION_ROWS} valueFormatter={(value) => String(value)} />
      </ChartCard>
      <ChartCard title="Requests by source">
        <BarTrend
          colors={CHART_COLORS}
          data={CHART_ROWS}
          series={[
            { dataKey: "rss", name: "RSS", color: PALETTE.blue },
            { dataKey: "browser", name: "Browser", color: PALETTE.violet },
          ]}
          stacked
          tooltip={<ChartTooltip colors={CHART_COLORS} />}
        />
      </ChartCard>
      <ChartCard title="Growth">
        <LineTrend
          colors={CHART_COLORS}
          data={CHART_ROWS}
          series={[
            { dataKey: "value", color: PALETTE.green },
            { dataKey: "at100", color: PALETTE.green, strokeWidth: 1.5, dash: "5 3" },
          ]}
          tooltip={<ChartTooltip colors={CHART_COLORS} />}
        />
      </ChartCard>
      <SeriesLegend
        colors={CHART_COLORS}
        entries={["rss", "browser"]}
        active={activeSeries}
        colorFor={(name) => (name === "rss" ? PALETTE.blue : PALETTE.violet)}
        onToggle={(name) => setActiveSeries((current) => (current === name ? null : name))}
      />
    </div>
  );
}
