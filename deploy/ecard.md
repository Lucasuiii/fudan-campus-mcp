# 校园一卡通流水

`fudan_ecard_transactions` 从复旦一卡通「消费查询」读取当前登录者的交易流水，返回北京时间、交易类型、商户、人民币金额和收支方向。默认查询最近 30 个自然日。可用 `start_day`、`end_day` 指定日期，含首尾两天。学校实际提供的流水决定可查的历史范围。

只启用校园卡工具，运行 `./deploy/stdio --module ecard`。在现有工具集上增开，运行 `./deploy/stdio --ecard`。两种方式都使用只读入口。在自己的专用连接中启用校园卡工具。

工具默认从第 1 页最多读 3 页。`pages` 可设为 1 至 10。如返回 `next_page`，沿用原日期参数，将其传给 `page` 继续查询。后续页失败时，`partial` 会保留已经读到的记录并给出续查页码。

首次登录或学校要求人工认证时，在实际运行 MCP 的机器上，用同一服务账户执行 `uv run --no-sync python -m fdu_mcp login --ecard`。在专用浏览器完成 UIS 登录后，从 MCP 发起查询。
