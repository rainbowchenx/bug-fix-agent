# 内部组件库转交

Agent3 只调查组件库问题。确认根因在组件库内部时，停止业务改码，在处理清单和 Excel 反馈表中标记「组件库问题，待转交」。由业务人员按照报告转交组件库维护团队。平台不代发工单、不拉取组件库独立仓库、不安装或升级包。

## 填写名单

平台仓中的 [空配置](../platform/bugfix_platform/component-libraries.json) 会随平台 ZIP 发布。直接使用解压包时，修改包内的 `bugfix_platform/component-libraries.json` 即可。若只针对一个工作区，可将文件放在 `work_dir/.bugfix/component-libraries.json`。多仓模式使用公共工作区根。工作区文件存在时整份替代平台名单。空模板不启用专项查询，格式错误会在标准错误中提示并忽略名单。

每个组件库填写一个对象。下面的名字均为示例。

```json
{
  "libraries": [
    {
      "name": "示例组件库",
      "packages": ["@example/ui", "@example/ui-theme"],
      "componentPrefixes": ["Example", "ex-"],
      "umdGlobals": ["ExampleUI"],
      "umdFiles": ["public/vendor/example-ui.min.js", "example-ui.css"]
    }
  ]
}
```

- `name` 填写团队熟悉的名称。至少填一项 `packages` 或 `umdFiles`，其他数组可留空。纯 npm 项目只需名称和包名。
- `packages` 填写完整包名，包括作用域，不带版本号、注册地址或凭据。主题样式如果单独发包，也要填写。
- `umdFiles` 填写业务仓里的实际 JS、CSS 等产物名或以 `/` 分隔的相对路径。按路径末尾的完整段匹配，不支持通配符。只填文件名会保护所有同名文件，建议为 `index.js` 等通用名称补齐目录。产物改名时同步更新名单。
- `componentPrefixes` 和 `umdGlobals` 用于追踪全局注册、别名及业务二次封装，仅提供线索。

## 归因和验证

Agent3 按需读取选定仓库中匹配名单的局部实现。npm 包从原项目的 `node_modules` 读取，按安装位置与分析分支的 `package-lock.json` 核对版本。没有锁文件时仅接受安装目录所属 `package.json` 中的精确版本。仅有版本范围、版本不符、链接到其他目录或缺少安装文件时，不能凭该包确认归属。UMD 直接读取分析分支中的本地产物。单文件读取上限为 16 MiB，单次返回最多 4000 个字符。

转交沿用 `outside_workspace`，标记 `blockers.kind=component_library`。需要当前票读取的实现原文、可核验的本地业务调用证据和业务侧排除依据。报告展示组件库名、引入方式、文件位置及 npm 版本。证据不足时保留待查原因，不能仅凭组件前缀或依赖声明转交。

已确认属于业务侧的传参、封装、样式覆盖等问题继续走原修复流程。禁止用业务层样式覆盖来掩盖组件库缺陷。已配置的 UMD 产物与 `node_modules` 受编辑和补丁交付检查保护。名单不能替代业务验收，请在首次运行时核对实际包版本、调用位置及问题复现条件。
