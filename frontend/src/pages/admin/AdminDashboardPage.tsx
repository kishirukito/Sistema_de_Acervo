import React from 'react';
import { useAuth } from '../../features/auth/AuthContext';
import { MetricCard } from '../../features/dashboard/components/MetricCard';
import { LoadingSpinner } from '../../components/ui/LoadingSpinner';
import { QuickActions } from '../../features/dashboard/components/QuickActions';
import {
  MonthlyLoansChart,
  CategoryConsultsChart,
} from '../../features/dashboard/components/SimpleChart';
import { ActiveUsersTypeChart } from '../../features/dashboard/components/ActiveUsersTypeChart';
import { RecentActivity } from '../../features/dashboard/components/RecentActivity';
import { AlertsPanel } from '../../features/dashboard/components/AlertsPanel';
import { fetchDashboardSnapshot } from '../../services/api/dashboard.service';
import { useQuery } from '@tanstack/react-query';
import '../../features/dashboard/dashboard.css';

/** Clave para el snapshot del dashboard. staleTime: 60s — datos estadísticos. */
const DASHBOARD_KEY = 'dashboard-snapshot' as const;

export const AdminDashboardPage: React.FC = () => {
  const { user } = useAuth();

  // ── React Query: dashboard snapshot ──────────────────────────────────────
  // Primera visita: lanza 3 peticiones paralelas en fetchDashboardSnapshot.
  // Regreso en < 60s: datos visibles inmediatamente desde caché sin re-fetch.
  const { data, isLoading } = useQuery({
    queryKey: [DASHBOARD_KEY],
    queryFn: ({ signal }) => fetchDashboardSnapshot(signal),
    staleTime: 60_000,          // 1 minuto — estadísticas no cambian en segundos
    refetchOnWindowFocus: false, // Evita re-fetch al cambiar de pestaña
    retry: 1,
  });

  const metrics           = data?.metrics           ?? [];
  const monthlyLoans      = data?.monthlyLoans      ?? [];
  const categoryConsults  = data?.categoryConsults  ?? [];
  const activeUsersByType = data?.activeUsersByType ?? [];
  const recentActivities  = data?.recentActivities  ?? [];
  const alerts            = data?.alerts            ?? [];
  const lastSyncTime      = data?.lastSyncTime      ?? '';

  const getGreeting = () => {
    const hour = new Date().getHours();
    if (hour < 12) return 'Buenos días';
    if (hour < 19) return 'Buenas tardes';
    return 'Buenas noches';
  };

  const adminDisplayName = user?.name ? user.name.split(' ')[0] : 'Administrador';
  const currentYear = new Date().getFullYear();

  return (
    <div className="dashboard-container">
      {/* Page Header */}
      <header className="dashboard-header">
        <div className="dashboard-header-titles">
          <h1 className="dashboard-welcome">{`${getGreeting()}, ${adminDisplayName}`}</h1>
          <p className="dashboard-subtitle">
            Aquí tienes el resumen en tiempo real de tu acervo bibliográfico.
          </p>
        </div>
        <QuickActions />
      </header>

      {/* 3 Metric Cards: Total de libros, Préstamos activos y Préstamos vencidos */}
      <section className="dashboard-metrics-grid" aria-label="Métricas generales">
        {metrics.length === 0 && isLoading ? (
          <div style={{ gridColumn: '1 / -1', padding: '2.5rem 0' }}>
            <LoadingSpinner center size="lg" text="Cargando estadísticas en tiempo real..." />
          </div>
        ) : (
          metrics.map((metric) => (
            <MetricCard key={metric.id} data={metric} />
          ))
        )}
      </section>

      {/* 2 Charts Grid: Préstamos por mes y Libros por categoría (Mayor espacio horizontal) */}
      <section className="dashboard-charts-grid" aria-label="Estadísticas de circulación y catálogo">
        <MonthlyLoansChart
          data={monthlyLoans}
          title="Préstamos por mes"
          subtitle={`${currentYear} — Registro anual de circulación`}
        />
        <CategoryConsultsChart
          data={categoryConsults}
          title="Libros por categoría"
          subtitle="Distribución del acervo en catálogo (Dewey)"
        />
      </section>

      {/* Bottom Grid: Actividad Reciente (izq) y Columna Lateral (der: Gráfica de Usuarios y debajo Alertas) */}
      <section className="dashboard-bottom-grid" aria-label="Actividad, Usuarios Activos y Alertas">
        <RecentActivity items={recentActivities} />
        <div className="dashboard-side-column">
          <ActiveUsersTypeChart
            data={activeUsersByType}
            title="Usuarios activos por tipo"
            subtitle="Distribución de la comunidad lectora"
          />
          <AlertsPanel alerts={alerts} lastSyncTime={lastSyncTime} />
        </div>
      </section>
    </div>
  );
};
