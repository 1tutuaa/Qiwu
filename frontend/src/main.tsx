import React from "react";
import ReactDOM from "react-dom/client";
// 商城页面与智能导购共用 Java 交易服务。
import App from "./commerce/CommerceApp";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
