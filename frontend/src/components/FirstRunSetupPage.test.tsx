import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const firstRunSetup = vi.fn();

vi.mock("../api", () => ({
  api: {
    firstRunSetup: (...args: unknown[]) => firstRunSetup(...args),
  },
}));

import { FirstRunSetupPage, validateSetup } from "./FirstRunSetupPage";

describe("FirstRunSetupPage", () => {
  beforeEach(() => {
    firstRunSetup.mockReset();
    firstRunSetup.mockResolvedValue({ ok: true, username: "owner", setup_required: false });
  });

  afterEach(() => {
    cleanup();
  });

  it("校验默认账号、弱密码和确认密码", () => {
    expect(validateSetup("", "newpass123", "newpass123")).toBe("请填写新用户名");
    expect(validateSetup("admin", "newpass123", "newpass123")).toContain("默认的 admin");
    expect(validateSetup("owner", "123", "123")).toContain("至少 6 位");
    expect(validateSetup("owner", "adminadmin", "adminadmin")).toContain("默认密码");
    expect(validateSetup("ownername", "ownername", "ownername")).toContain("不能和用户名相同");
    expect(validateSetup("owner", "newpass123", "newpass124")).toContain("不一致");
    expect(validateSetup("owner", "newpass123", "newpass123")).toBeNull();
  });

  it("显示校验错误且不发请求", async () => {
    const user = userEvent.setup();
    render(<FirstRunSetupPage onDone={vi.fn()} />);

    const submit = screen.getByRole("button", { name: "保存并进入" });
    expect(submit).toBeDisabled();

    await user.type(screen.getByPlaceholderText("不能继续使用 admin"), "admin");
    await user.type(screen.getByPlaceholderText("至少 6 位，不能沿用默认密码"), "newpass123");
    await user.type(screen.getByPlaceholderText("再输入一次新密码"), "newpass123");
    await user.click(submit);

    expect(await screen.findByRole("alert")).toHaveTextContent("默认的 admin");
    expect(firstRunSetup).not.toHaveBeenCalled();
  });

  it("可切换显示密码并提交新凭据", async () => {
    const user = userEvent.setup();
    const onDone = vi.fn();
    render(<FirstRunSetupPage onDone={onDone} />);

    const password = screen.getByPlaceholderText("至少 6 位，不能沿用默认密码") as HTMLInputElement;
    expect(password.type).toBe("password");
    await user.click(screen.getByRole("button", { name: "显示新密码" }));
    expect(password.type).toBe("text");
    await user.click(screen.getByRole("button", { name: "隐藏新密码" }));
    expect(password.type).toBe("password");

    await user.type(screen.getByPlaceholderText("不能继续使用 admin"), "owner");
    await user.type(password, "newpass123");
    await user.type(screen.getByPlaceholderText("再输入一次新密码"), "newpass123");
    await user.click(screen.getByRole("button", { name: "保存并进入" }));

    await waitFor(() => expect(firstRunSetup).toHaveBeenCalledWith("owner", "newpass123"));
    expect(await screen.findByRole("heading", { name: "安全设置完成" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("正在进入 Suk");

    await user.click(screen.getByRole("button", { name: "进入 Suk" }));
    expect(onDone).toHaveBeenCalledWith("owner");
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("展示后端错误并允许重试", async () => {
    firstRunSetup.mockRejectedValueOnce(new Error("新密码不能继续使用默认密码"));
    const user = userEvent.setup();
    render(<FirstRunSetupPage onDone={vi.fn()} />);

    await user.type(screen.getByPlaceholderText("不能继续使用 admin"), "owner");
    await user.type(screen.getByPlaceholderText("至少 6 位，不能沿用默认密码"), "newpass123");
    await user.type(screen.getByPlaceholderText("再输入一次新密码"), "newpass123");
    await user.click(screen.getByRole("button", { name: "保存并进入" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("默认密码");
    expect(screen.getByRole("button", { name: "保存并进入" })).not.toBeDisabled();
  });
});