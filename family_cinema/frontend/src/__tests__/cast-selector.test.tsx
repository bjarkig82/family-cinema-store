// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { CastSelector } from "../components/CastSelector";

afterEach(cleanup);

const devices = [
  { registry_id: "living-room", name: "Living room", state: "idle" },
  { registry_id: "bedroom", name: "Bedroom", state: "unavailable" },
];

it("labels the preferred device, disables offline receivers, and reports selection without starting playback", () => {
  const onChange = vi.fn();
  render(<CastSelector label="Cast receiver" devices={devices} value="" preferredId="living-room" onChange={onChange} />);
  const picker = screen.getByRole("combobox", { name: "Cast receiver" });
  expect((screen.getByRole("option", { name: /Bedroom/ }) as HTMLOptionElement).disabled).toBe(true);
  expect(screen.getByRole("option", { name: /Living room.*preferred/i })).toBeDefined();
  fireEvent.change(picker, { target: { value: "living-room" } });
  expect(onChange).toHaveBeenCalledWith("living-room");
});

it("does not make cached receivers selectable after discovery fails", () => {
  const reload = vi.fn();
  render(<CastSelector label="Cast receiver" devices={devices} value="living-room" error="Receiver discovery failed" reload={reload} onChange={vi.fn()} />);
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(screen.getByText("Receiver discovery failed")).toBeDefined();
  fireEvent.click(screen.getByRole("button", { name: /try again/i }));
  expect(reload).toHaveBeenCalledOnce();
});
