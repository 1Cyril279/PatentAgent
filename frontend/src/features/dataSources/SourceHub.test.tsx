// @vitest-environment jsdom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { SourceHub } from "./SourceHub";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it("does not dispatch a job until its preview is confirmed", async () => {
  const source = {
    id: "local_search",
    config: {
      name: "本机检索",
      kind: "library",
      operation: "search",
      cost: 0,
      priority: 1,
    },
    enabled: 1,
    verified: 1,
  };
  const fetcher = vi.fn(async (url: string) => ({
    ok: true,
    json: async () =>
      url.includes("previews")
        ? { sources: [source], preview_id: "example" }
        : { sources: [source], runs: [], plans: [], mode: { service: 0 } },
  }));
  vi.stubGlobal("fetch", fetcher);
  render(<SourceHub />);
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("管理与采集 →"));
  fireEvent.click(await screen.findByText("使用"));
  fireEvent.click(screen.getByText("预览发送范围与费用"));
  const button = await screen.findByText("确认执行");
  expect(fetcher.mock.calls.some(([url]) => url.endsWith("/runs"))).toBe(false);
  fireEvent.click(button);
  await waitFor(() =>
    expect(
      fetcher.mock.calls.filter(([url]) => url.endsWith("/runs")),
    ).toHaveLength(1),
  );
  await screen.findByText("开启独立后台");
});
