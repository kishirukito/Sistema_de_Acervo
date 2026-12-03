import { supabase } from './supabase';
import type { Book, User } from '../../types';
import { MOCK_BOOKS } from '../../mocks/data';
import { resolveCategory } from '../../constants';

function normalizePersonText(value: string): string {
  return value
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function getCurrentSessionUser(): User | null {
  try {
    const raw = localStorage.getItem('acervo_user');
    return raw ? (JSON.parse(raw) as User) : null;
  } catch {
    return null;
  }
}

function isThesisBook(book: Book): boolean {
  return (
    book.materialTypeId === 2 ||
    normalizePersonText(book.materialType || '').includes('tesis')
  );
}

function doesThesisBelongToUser(book: Book, user: User): boolean {
  if (book.createdById && user.id && book.createdById === user.id) {
    return true;
  }

  const identifier = (user.identifierCode || '').trim().toLowerCase();
  if (identifier.length >= 4) {
    const dewey = (book.deweyCode || '').toLowerCase();
    const isbn = (book.isbn || '').toLowerCase();
    if (dewey.includes(identifier) || isbn.includes(identifier)) {
      return true;
    }
  }

  const userTokens = normalizePersonText(user.name || '').split(' ').filter(Boolean);
  const authorTokens = normalizePersonText(book.author || '').split(' ').filter(Boolean);
  if (userTokens.length >= 2 && authorTokens.length >= 2) {
    const allUserInAuthor = userTokens.every((t) => authorTokens.includes(t));
    const allAuthorInUser = authorTokens.every((t) => userTokens.includes(t));
    if (allUserInAuthor || allAuthorInUser) {
      return true;
    }
  }

  return false;
}

function canSessionUserViewBook(book: Book): boolean {
  const user = getCurrentSessionUser();
  if (!user || user.kind === 'ADMINISTRATIVE') {
    return true;
  }
  if (!isThesisBook(book)) {
    return true;
  }
  return doesThesisBelongToUser(book, user);
}

function mapSupabaseBookToBook(b: any): Book {
  const autores = b.libro_autores?.map((la: any) => la.autores?.nombre).filter(Boolean).join(', ') || 'Autor Desconocido';
  const editorial = b.editoriales?.nombre || 'Editorial Académica';
  const ejemplaresRaw = Array.isArray(b.ejemplares) ? b.ejemplares : [];
  const ejemplares = ejemplaresRaw.filter((e: any) => !e.fecha_baja && e.estado !== 'extraviado');
  const disponibles = ejemplares.filter((e: any) => e.estado === 'disponible').length;
  const resumen = b.resumenes_ia?.[0];

  // Prioritize canonical category from libro_temas; fall back to clasificacion_dewey
  let category = '000';
  if (Array.isArray(b.libro_temas) && b.libro_temas.length > 0) {
    const firstTema = b.libro_temas[0]?.temas?.codigo || b.libro_temas[0]?.temas?.nombre;
    if (firstTema) category = firstTema;
  }
  if ((!category || category === '000') && b.clasificacion_dewey) {
    const resolved = resolveCategory(b.clasificacion_dewey);
    category = resolved ? resolved.code : b.clasificacion_dewey;
  }

  return {
    id: b.id,
    isbn: b.isbn || '',
    title: b.titulo || 'Sin título',
    author: autores,
    publisher: editorial,
    publishYear: b.anio_publicacion || 2024,
    category,
    totalCopies: ejemplares.length,
    availableCopies: disponibles,
    location: ejemplares[0]?.ubicacion_estante || 'Pasillo 2, Estante A',
    coverUrl: b.portada_url,
    description: resumen?.resumen_texto || 'Obra especializada del acervo bibliográfico institucional.',
    topics: resumen?.palabras_clave?.split(',').map((s: string) => s.trim()) || ['Software', 'Ingeniería'],
    materialTypeId: b.tipo_material_id ?? b.tipos_material?.id ?? null,
    materialType: b.tipos_material?.nombre || '',
    deweyCode: b.clasificacion_dewey || '',
    createdById: b.creado_por_id || undefined,
  };
}

export const booksService = {
  async getAll(): Promise<Book[]> {
    try {
      const batchSize = 1000;
      let offset = 0;
      const allRows: any[] = [];

      while (true) {
        const { data, error } = await supabase
          .from('libros')
          .select('*, tipos_material(id,nombre), libro_autores(*, autores(*)), editoriales(*), ejemplares(*), resumenes_ia(*), libro_temas(*, temas(*))')
          .order('created_at', { ascending: false })
          .order('id', { ascending: true })
          .range(offset, offset + batchSize - 1);

        if (error) {
          if (allRows.length > 0) break;
          return MOCK_BOOKS.filter(canSessionUserViewBook);
        }

        if (!data || data.length === 0) {
          break;
        }

        allRows.push(...data);
        if (data.length < batchSize) {
          break;
        }
        offset += batchSize;
      }

      if (allRows.length === 0) {
        return MOCK_BOOKS.filter(canSessionUserViewBook);
      }

      return allRows.map(mapSupabaseBookToBook).filter(canSessionUserViewBook);
    } catch {
      return MOCK_BOOKS.filter(canSessionUserViewBook);
    }
  },

  async getById(id: string): Promise<Book | undefined> {
    try {
      const { data, error } = await supabase
        .from('libros')
        .select('*, tipos_material(id,nombre), libro_autores(*, autores(*)), editoriales(*), ejemplares(*), resumenes_ia(*), libro_temas(*, temas(*))')
        .eq('id', id)
        .single();

      if (error || !data) {
        const mock = MOCK_BOOKS.find((b) => b.id === id);
        return mock && canSessionUserViewBook(mock) ? mock : undefined;
      }

      const mapped = mapSupabaseBookToBook(data);
      return canSessionUserViewBook(mapped) ? mapped : undefined;
    } catch {
      const mock = MOCK_BOOKS.find((b) => b.id === id);
      return mock && canSessionUserViewBook(mock) ? mock : undefined;
    }
  },

  async create(data: Omit<Book, 'id'>): Promise<Book> {
    const payload = {
      isbn: data.isbn,
      titulo: data.title,
      autor: data.author,
      editorial: data.publisher,
      anio_publicacion: data.publishYear,
      categoria: data.category,
      total_copias: data.totalCopies || 1,
      ubicacion: data.location || 'Estante A-1, Nivel 1',
      descripcion: data.description || '',
      portada_url: data.coverUrl || '',
      ejemplares_items: (data as any).ejemplares_items || (data as any).ejemplares,
    };

    // 1. Intento principal mediante Backend Proxy (Bypasses RLS completamente con Service Role)
    try {
      const token = localStorage.getItem('acervo_token');
      const authHeaders: Record<string, string> = {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      };

      let res = await fetch('/api/v1/data/libros', {
        method: 'POST',
        headers: authHeaders,
        body: JSON.stringify(payload),
      });

      if (!res.ok && res.status !== 401 && res.status !== 403) {
        res = await fetch('http://127.0.0.1:8000/api/v1/data/libros', {
          method: 'POST',
          headers: authHeaders,
          body: JSON.stringify(payload),
        });
      }

      if (res.ok) {
        const created = await res.json();
        return {
          ...data,
          id: created.id,
        };
      }
    } catch (backendErr) {
      console.warn('[booksService] Backend proxy create failed, trying direct Supabase fallback:', backendErr);
    }

    // 2. Respaldo directo en Supabase
    try {
      const { data: newBook, error } = await supabase
        .from('libros')
        .insert({
          isbn: data.isbn,
          titulo: data.title,
          anio_publicacion: data.publishYear,
          portada_url: data.coverUrl,
        })
        .select()
        .single();

      if (!error && newBook) {
        if (data.description) {
          try {
            await supabase.from('resumenes_ia').insert({
              libro_id: newBook.id,
              resumen_texto: data.description,
              palabras_clave: Array.isArray(data.topics) ? data.topics.join(', ') : 'Referencia Académica, CIU',
              modelo_usado: 'llama3.2:3b',
            });
          } catch (iaErr) {
            console.warn('[booksService] Could not insert resumen_ia:', iaErr);
          }
        }
        return {
          ...data,
          id: newBook.id,
        };
      }
    } catch (err) {
      console.warn('[booksService] Direct Supabase insert failed (likely RLS):', err);
    }

    const localBook: Book = {
      ...data,
      id: `book-${Date.now()}`,
    };
    MOCK_BOOKS.unshift(localBook);
    return localBook;
  },
};
