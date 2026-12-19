// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { DatasetsPage } from "./DatasetsPage";
import * as api from "../../api";

vi.mock("../../api", () => ({ uploadDataset:vi.fn(), fetchImport:vi.fn(), fetchDatasetVersions:vi.fn(), updateDataset:vi.fn() }));
vi.mock("./AcquisitionPanel", () => ({ AcquisitionPanel:() => null }));
afterEach(cleanup);

it("shows restart recovery and enables reupload after the terminal response", async () => {
  vi.mocked(api.uploadDataset).mockResolvedValue({import_id:"job", dataset_id:"dataset", files:["demo.jsonl"], status:"queued"});
  vi.mocked(api.fetchImport).mockResolvedValue({id:"job", status:"failed", error_category:"import_interrupted",
    error:"导入因服务重启中断，请重新上传", created_at:"", updated_at:"", metrics:{progress:100}});
  const changed = vi.fn();
  const view = render(<DatasetsPage datasets={[]} activeSessionId="session" onChanged={changed} onError={vi.fn()}/>);
  const button = screen.getByRole("button", {name:"上传并导入"}) as HTMLButtonElement;
  fireEvent.change(view.container.querySelector('input[type="file"]')!, {target:{files:[new File(["{}"], "demo.jsonl")]}});
  fireEvent.click(button);
  expect(button.disabled).toBe(true);
  await screen.findByText("导入因服务重启中断，请重新上传", {}, {timeout:3000});
  expect(button.disabled).toBe(false);
  expect(changed).toHaveBeenCalledOnce();
  expect(api.fetchImport).toHaveBeenCalledOnce();
});

it("resumes a pending import after remount and retries a failed status request", async () => {
  sessionStorage.setItem("pendingImport","resume");
  vi.mocked(api.fetchImport).mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({
    id:"resume",status:"completed",created_at:"",updated_at:"",metrics:{progress:100,deduplicated:true,dataset_id:"original"}
  });
  const changed=vi.fn();
  render(<DatasetsPage datasets={[]} activeSessionId="s" onChanged={changed} onError={vi.fn()}/>);
  const retry=await screen.findByText("重新查询导入进度",{}, {timeout:3000});
  expect((screen.getByText("上传并导入") as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(retry);
  await screen.findByText("original",{}, {timeout:3000});
  expect(changed).toHaveBeenCalledOnce();
  expect(sessionStorage.getItem("pendingImport")).toBeNull();
});

it("keeps historical bindings visible, refreshes versions and confirms archive",async()=>{
  const version={id:"v2",dataset_id:"d",content_hash:"abc",schema_version:1,sources:[],record_count:2,field_coverage:{}};
  const dataset={id:"d",name:"sample",source_root:"",status:"ready" as const,latest_version:version,version_count:2};
  const old={...version,id:"v1"};
  vi.mocked(api.fetchDatasetVersions).mockResolvedValueOnce({versions:[version,old]});
  const error=vi.fn();
  const props={activeSessionId:"s",activeVersionId:"v1",onChanged:vi.fn(),onError:error};
  const view=render(<DatasetsPage {...props} datasets={[dataset]}/>);
  await screen.findByText("切换到最新版");
  expect(screen.getByText(/当前版本 v1 · 最新版 v2/)).toBeTruthy();
  const latest={...version,id:"v3"};
  vi.mocked(api.fetchDatasetVersions).mockResolvedValueOnce({versions:[latest,version,old]});
  view.rerender(<DatasetsPage {...props} datasets={[{...dataset,version_count:3,latest_version:latest}]}/>);
  await screen.findByText("v3");
  const confirm=vi.spyOn(window,"confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  try {
    fireEvent.click(screen.getByText("归档"));
    expect(api.updateDataset).not.toHaveBeenCalled();
    vi.mocked(api.updateDataset).mockRejectedValueOnce(new Error("unavailable"));
    fireEvent.click(screen.getByText("归档"));
    await vi.waitFor(()=>expect(error).toHaveBeenCalledWith(expect.stringContaining("unavailable")));
  } finally {confirm.mockRestore();}
});
