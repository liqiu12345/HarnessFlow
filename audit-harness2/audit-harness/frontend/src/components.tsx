import type { ReactNode } from "react";
import { stateNames, tone } from "./model";
export function Badge({
  children,
  color = "gray",
}: {
  children: ReactNode;
  color?: string;
}) {
  return <span className={`badge ${color}`}>{children}</span>;
}
export function State({ status }: { status: string }) {
  return (
    <Badge color={tone(status)}>
      <span className="status-dot" />
      {stateNames[status] || status}
    </Badge>
  );
}
export function Message({
  children,
  retry,
}: {
  children: ReactNode;
  retry?: () => void;
}) {
  return (
    <div className="message" role="status">
      {children}
      {retry && <button onClick={retry}>重试</button>}
    </div>
  );
}
export function ErrorNotice({
  error,
  retry,
}: {
  error: string;
  retry: () => void;
}) {
  return error ? (
    <div className="notice red" role="alert">
      {error}
      <button onClick={retry}>重新获取</button>
    </div>
  ) : null;
}
export function Panel({
  title,
  aside,
  children,
  className = "",
}: {
  title: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      <div className="panel-heading">
        <h2>{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}
