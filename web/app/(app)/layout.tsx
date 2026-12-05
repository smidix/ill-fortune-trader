import { LiveProvider } from "@/components/LiveProvider";
import { Shell } from "@/components/Shell";
import { ToastProvider } from "@/components/Toast";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <ToastProvider>
      <LiveProvider>
        <Shell>{children}</Shell>
      </LiveProvider>
    </ToastProvider>
  );
}
