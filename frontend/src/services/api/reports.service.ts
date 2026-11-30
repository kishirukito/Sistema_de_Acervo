import { apiClient } from './client';
import type { SiabucReportData } from '../../features/reports/reports.types';
import type { ReportModel } from '../../features/reports/reports-templates.types';

export const DEFAULT_SIABUC_DATA: SiabucReportData = {
  circulacion: {
    total_prestamos: 0,
    prestamos_sala: 0,
    prestamos_domicilio: 0,
    renovaciones: 0,
    prestamos_por_tipo_usuario: [],
    prestamos_por_carrera: [],
    frecuencia_acervo: [],
    sanciones: {
      usuarios_sancionados: 0,
      total_sanciones: 0,
      monto_total: 0,
      monto_pendiente: 0,
      monto_recaudado: 0,
      por_tipo: [],
      detalle: [],
    },
  },
  procesos_tecnicos: {
    total_titulos: 0,
    total_ejemplares: 0,
    productividad_catalogador: [],
    altas_por_periodo: [],
  },
  inventario: {
    existencias_totales: 0,
    distribucion_estados: [],
    existencias_dewey: [],
    perdidos_o_bajas: 0,
  },
  servicios: {
    espacios: {
      total_espacios: 0,
      total_reservas: 0,
      uso_por_espacio: [],
      detalle_reservas: [],
    },
    computo: {
      total_equipos: 0,
      total_sesiones: 0,
      minutos_totales: 0,
      horas_totales: 0,
      detalle_sesiones: [],
    },
  },
  resumen_ejecutivo: {
    metricas: {
      totalLoans: 0,
      totalLoansGrowth: '0 registros',
      activeLoans: 0,
      returnedLoans: 0,
      returnedGrowth: '0 devueltos',
      overdueLoans: 0,
      overdueDifference: 'Sin retrasos',
    },
    tendencia_mensual: [],
    libros_top: [],
    distribucion_estados: [],
    categorias_solicitadas: [],
    actividad_reciente: [],
    alertas: {
      ejemplares_no_disponibles: 0,
      multas_pendientes: 0,
      prestamos_vencidos: 0,
    },
  },
  catalogos: {
    usuarios: [],
    espacios: [],
    equipos: [],
    ejemplares: [],
  },
};

function getAuthHeaders(): Record<string, string> {
  const token = localStorage.getItem('acervo_token');
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  };
  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
  }
  return headers;
}

export type SiabucTabName = 'circulacion' | 'procesos' | 'inventario' | 'servicios';

async function fetchWithTimeout(url: string, options: RequestInit = {}, timeoutMs = 15000): Promise<Response> {
  const controller = new AbortController();
  const externalSignal = options.signal;
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener('abort', () => controller.abort(), { once: true });
    }
  }
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

export async function fetchSiabucResumen(
  startDate?: string,
  endDate?: string,
  signal?: AbortSignal
): Promise<SiabucReportData['resumen_ejecutivo']> {
  const params: Record<string, string> = {};
  if (startDate) params.start_date = startDate;
  if (endDate) params.end_date = endDate;

  try {
    const res = await apiClient.get<SiabucReportData['resumen_ejecutivo']>('/v1/reports/siabuc/resumen', {
      params,
      signal,
    });
    if (res.data && res.data.metricas) {
      return res.data;
    }
  } catch (error: any) {
    if (error?.name === 'AbortError' || error?.name === 'CanceledError') throw error;
    try {
      const qs = new URLSearchParams(params).toString();
      const url = `/api/v1/reports/siabuc/resumen${qs ? `?${qs}` : ''}`;
      const fallbackRes = await fetchWithTimeout(url, { headers: getAuthHeaders(), signal });
      if (fallbackRes.ok) {
        const json = await fallbackRes.json();
        if (json && json.metricas) return json;
      }
    } catch (e2) {
      console.error('Error fetching SIABUC resumen:', e2);
    }
  }

  return DEFAULT_SIABUC_DATA.resumen_ejecutivo;
}

export async function fetchSiabucTab<K extends SiabucTabName>(
  tab: K,
  startDate?: string,
  endDate?: string,
  signal?: AbortSignal
): Promise<
  K extends 'circulacion'
    ? SiabucReportData['circulacion']
    : K extends 'procesos'
    ? SiabucReportData['procesos_tecnicos']
    : K extends 'inventario'
    ? SiabucReportData['inventario']
    : SiabucReportData['servicios']
> {
  const params: Record<string, string> = {};
  if (startDate) params.start_date = startDate;
  if (endDate) params.end_date = endDate;

  try {
    const res = await apiClient.get(`/v1/reports/siabuc/tab/${tab}`, { params, signal });
    if (res.data) {
      return res.data;
    }
  } catch (error: any) {
    if (error?.name === 'AbortError' || error?.name === 'CanceledError') throw error;
    try {
      const qs = new URLSearchParams(params).toString();
      const url = `/api/v1/reports/siabuc/tab/${tab}${qs ? `?${qs}` : ''}`;
      const fallbackRes = await fetchWithTimeout(url, { headers: getAuthHeaders(), signal });
      if (fallbackRes.ok) {
        return await fallbackRes.json();
      }
    } catch (e2) {
      console.error(`Error fetching SIABUC tab ${tab}:`, e2);
    }
  }

  if (tab === 'circulacion') return DEFAULT_SIABUC_DATA.circulacion as any;
  if (tab === 'procesos') return DEFAULT_SIABUC_DATA.procesos_tecnicos as any;
  if (tab === 'inventario') return DEFAULT_SIABUC_DATA.inventario as any;
  return DEFAULT_SIABUC_DATA.servicios as any;
}

export async function fetchSiabucCatalogos(signal?: AbortSignal): Promise<SiabucReportData['catalogos']> {
  try {
    const res = await apiClient.get<SiabucReportData['catalogos']>('/v1/reports/siabuc/catalogos', { signal });
    if (res.data && Array.isArray(res.data.usuarios)) {
      return res.data;
    }
  } catch (error: any) {
    if (error?.name === 'AbortError' || error?.name === 'CanceledError') throw error;
    try {
      const fallbackRes = await fetchWithTimeout('/api/v1/reports/siabuc/catalogos', {
        headers: getAuthHeaders(),
        signal,
      });
      if (fallbackRes.ok) {
        return await fallbackRes.json();
      }
    } catch (e2) {
      console.error('Error fetching SIABUC catalogos:', e2);
    }
  }

  return DEFAULT_SIABUC_DATA.catalogos;
}

export async function fetchSiabucReports(startDate?: string, endDate?: string): Promise<SiabucReportData> {
  const params: Record<string, string> = {};
  if (startDate) params.start_date = startDate;
  if (endDate) params.end_date = endDate;

  try {
    const res = await apiClient.get<SiabucReportData>('/v1/reports/siabuc', { params });
    if (res.data && res.data.circulacion) {
      return res.data;
    }
  } catch (error) {
    try {
      const searchParams = new URLSearchParams(params).toString();
      const url = `/api/v1/reports/siabuc${searchParams ? `?${searchParams}` : ''}`;
      const fallbackRes = await fetch(url, {
        headers: getAuthHeaders(),
      });
      if (fallbackRes.ok) {
        const json = await fallbackRes.json();
        if (json && json.circulacion) {
          return json;
        }
      }
    } catch (e2) {
      console.error('Error fetching SIABUC reports:', e2);
    }
  }

  return DEFAULT_SIABUC_DATA;
}

export async function createSancion(data: {
  usuario_id: string;
  tipo_sancion: string;
  monto_multa: number;
  estado_pago: string;
  motivo: string;
}) {
  const res = await fetch('/api/v1/reports/sancion', {
    method: 'POST',
    headers: getAuthHeaders(),
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function createReservaEspacio(data: {
  usuario_id: string;
  espacio_id: number;
  inicio: string;
  fin: string;
  estado?: string;
}) {
  const res = await fetch('/api/v1/reports/reserva-espacio', {
    method: 'POST',
    headers: getAuthHeaders(),
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function createSesionComputo(data: {
  usuario_id: string;
  equipo_id: number;
  duracion_minutos: number;
}) {
  const res = await fetch('/api/v1/reports/sesion-computo', {
    method: 'POST',
    headers: getAuthHeaders(),
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function updateEjemplarEstado(data: {
  ejemplar_id: string;
  estado: string;
  observaciones?: string;
}) {
  const res = await fetch('/api/v1/reports/ejemplar-estado', {
    method: 'POST',
    headers: getAuthHeaders(),
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function fetchReportModel(params: {
  reportId: string;
  startDate?: string;
  endDate?: string;
  search?: string;
  page?: number;
  pageSize?: number;
  signal?: AbortSignal;
}): Promise<ReportModel> {
  const qs = new URLSearchParams();
  qs.set('report_id', params.reportId);
  if (params.startDate) qs.set('start_date', params.startDate);
  if (params.endDate) qs.set('end_date', params.endDate);
  if (params.search && params.search.trim()) qs.set('search', params.search.trim());
  qs.set('page', String(params.page ?? 1));
  qs.set('page_size', String(params.pageSize ?? 25));

  const res = await fetchWithTimeout(`/api/v1/reports/model?${qs.toString()}`, {
    method: 'GET',
    headers: getAuthHeaders(),
    signal: params.signal,
  });
  if (!res.ok) {
    let detail = `Error ${res.status} al consultar el modelo del reporte.`;
    try {
      const errJson = await res.json();
      if (errJson?.detail) detail = errJson.detail;
    } catch {
      // keep default detail
    }
    throw new Error(detail);
  }
  return res.json();
}

export async function downloadReportFile(params: {
  format: 'excel' | 'pdf';
  reportId: string;
  startDate?: string;
  endDate?: string;
  search?: string;
}): Promise<string> {
  const qs = new URLSearchParams();
  qs.set('report_id', params.reportId);
  if (params.startDate) qs.set('start_date', params.startDate);
  if (params.endDate) qs.set('end_date', params.endDate);
  if (params.search && params.search.trim()) qs.set('search', params.search.trim());

  const res = await fetchWithTimeout(`/api/v1/reports/export/${params.format}?${qs.toString()}`, {
    method: 'GET',
    headers: getAuthHeaders(),
  }, 60000);

  if (!res.ok) {
    let detail = `Error ${res.status} al exportar el archivo ${params.format.toUpperCase()}.`;
    try {
      const errJson = await res.json();
      if (errJson?.detail) detail = errJson.detail;
    } catch {
      // keep default detail
    }
    throw new Error(detail);
  }

  const blob = await res.blob();
  const ext = params.format === 'excel' ? 'xlsx' : 'pdf';
  let filename = `reporte_${params.reportId}.${ext}`;
  const disposition = res.headers.get('Content-Disposition');
  if (disposition) {
    const match = disposition.match(/filename="?([^"]+)"?/i);
    if (match && match[1]) {
      filename = match[1];
    }
  }

  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);

  return filename;
}
