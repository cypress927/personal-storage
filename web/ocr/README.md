# 本机图片识别资源

这些资源编入可执行文件，由网盘主机在本地分析子进程中加载。浏览器只读取搜索结果及位置。更新依赖时需一并核对 `src/engine.js`、识别核心、语言包及文字坐标的兼容性。

| 资源 | 上游 npm 包 | 选取内容 |
| --- | --- | --- |
| WebAssembly | tesseract.js-core 6.0.0 | tesseract-core-lstm.wasm.js，包含 WebAssembly 字节码 |
| 简体中文 | @tesseract.js-data/chi_sim 1.0.0 | 4.0.0_best_int/chi_sim.traineddata.gz |
| 英文 | @tesseract.js-data/eng 1.0.0 | 4.0.0_best_int/eng.traineddata.gz |

引擎与模型来源为 [Tesseract.js Core](https://github.com/naptha/tesseract.js-core) 和 [Tesseract 数据](https://github.com/naptha/tessdata)。上游许可见本目录 LICENSE.md 和 CORE-LICENSE。V8 和 Rust 绑定的许可见 `tools/licenses/`。程序运行时也可访问 `/licenses`。
