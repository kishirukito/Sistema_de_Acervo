export interface FavoriteBookItem {
  id: string;
  title: string;
  author: string;
  category?: string;
  publicationYear?: string | number;
  coverColor?: string;
  coverUrl?: string;
  savedAt: string;
}

function getStorageKey(userId?: string): string {
  return `acervo_favorites_${userId || 'guest'}`;
}

export function getFavoriteBooks(userId?: string): FavoriteBookItem[] {
  try {
    const raw = localStorage.getItem(getStorageKey(userId));
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

export function isBookFavorite(userId: string | undefined, bookId: string): boolean {
  if (!bookId) return false;
  return getFavoriteBooks(userId).some((item) => item.id === bookId);
}

export function toggleFavoriteBook(
  userId: string | undefined,
  book: Omit<FavoriteBookItem, 'savedAt'>
): boolean {
  const current = getFavoriteBooks(userId);
  const exists = current.some((item) => item.id === book.id);
  const next = exists
    ? current.filter((item) => item.id !== book.id)
    : [{ ...book, savedAt: new Date().toISOString() }, ...current];

  try {
    localStorage.setItem(getStorageKey(userId), JSON.stringify(next));
  } catch {
    // ignore storage quota errors
  }
  return !exists;
}

export function removeFavoriteBook(
  userId: string | undefined,
  bookId: string
): FavoriteBookItem[] {
  const next = getFavoriteBooks(userId).filter((item) => item.id !== bookId);
  try {
    localStorage.setItem(getStorageKey(userId), JSON.stringify(next));
  } catch {
    // ignore storage quota errors
  }
  return next;
}
