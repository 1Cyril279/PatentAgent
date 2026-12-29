// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Overview } from "./Overview";

afterEach(cleanup);

it("uses current session counts and retains additional capabilities in both views", () => {
  const choose = vi.fn();
  render(<Overview summary={{ total_patents: 321, year_range: [2014, 2020], ipc_sections: ["A", "G"], top_applicants: [] }}
    capabilities={[{
      id: "extra", name: "扩展能力", description: "", icon: "chart", availability: "partial",
      prompts: ["扩展问题"], tool_names: ["a", "b"], tool_count: 2, available_tool_count: 1,
      tools: [{ name: "a", available: true }, { name: "b", available: false, reason: "缺少字段" }],
    }]}
    tools={[
      { name: "a", parameters: {}, description: "" },
      { name: "b", parameters: {}, description: "", availability: { available: false } },
    ]}
    onPrompt={choose} onManage={vi.fn()} onTools={vi.fn()} />);
  expect(screen.getByText("321")).toBeTruthy();
  expect(screen.getByText("2", { selector: "strong" })).toBeTruthy();
  expect(screen.getByText("1", { selector: "strong" })).toBeTruthy();
  expect(screen.getByTitle(/缺少字段/)).toBeTruthy();
  expect(screen.getByText("扩展能力")).toBeTruthy();
  const list = screen.getByRole("button", { name: "列表" });
  fireEvent.click(list);
  expect(list.getAttribute("aria-pressed")).toBe("true");
  expect(choose).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "扩展问题" }));
  expect(choose).toHaveBeenCalledWith("扩展问题");
});

it("shows missing metrics without inventing counts and opens dataset management", () => {
  const manage = vi.fn();
  render(<Overview summary={null} capabilities={[]} onPrompt={vi.fn()} onManage={manage} onTools={vi.fn()} />);
  expect(screen.getAllByText("—")).toHaveLength(3);
  fireEvent.click(screen.getByRole("button", { name: "前往数据集" }));
  expect(manage).toHaveBeenCalledOnce();
});
