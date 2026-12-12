# 本机图片识别资源

这些资源随可执行文件分发。浏览器首次处理图片时从当前网盘加载，未使用外部 CDN 或模型缓存。更新依赖时需一并核对页面、工作线程、核心和语言包的兼容性。

| 资源 | 上游 npm 包 | 选取内容 |
| --- | --- | --- |
| 页面与识别线程 | tesseract.js 6.0.1 | dist/tesseract.min.js、dist/worker.min.js 和随附许可声明 |
| WebAssembly | tesseract.js-core 6.0.0 | tesseract-core-lstm.wasm.js，包含 WebAssembly 字节码 |
| 简体中文 | @tesseract.js-data/chi_sim 1.0.0 | 4.0.0_best_int/chi_sim.traineddata.gz |
| 英文 | @tesseract.js-data/eng 1.0.0 | 4.0.0_best_int/eng.traineddata.gz |

引擎与模型来源分别为 [Tesseract.js](https://github.com/naptha/tesseract.js)、[Tesseract.js Core](https://github.com/naptha/tesseract.js-core) 和 [Tesseract 数据](https://github.com/naptha/tessdata)。上游许可与构建产物的第三方声明见本目录 LICENSE.md、CORE-LICENSE 和两个 LICENSE.txt 文件。
