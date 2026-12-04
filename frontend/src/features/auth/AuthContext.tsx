import React, { createContext, useContext, useState, useEffect } from 'react';
import type { User } from './auth.types';
import {
  saveMockSession,
  getMockSession,
  clearMockSession,
  isTokenExpired,
} from './auth.mock';
import {
  handleExpiredSession,
  installFetchAuthInterceptor,
  SESSION_EXPIRED_EVENT,
} from './sessionExpiry';

interface AuthContextType {
  user: User | null;
  isAuthenticated: boolean;
  login: (emailOrUser: string | User) => Promise<User>;
  updateCurrentUser: (updatedUser: Partial<User>) => void;
  logout: () => void;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(() => {
    const sessionUser = getMockSession();
    if (sessionUser) return sessionUser;

    const token = localStorage.getItem('acervo_token');
    if (isTokenExpired(token)) {
      clearMockSession();
      return null;
    }

    const saved = localStorage.getItem('acervo_current_user');
    if (saved) {
      try {
        return JSON.parse(saved);
      } catch {
        return null;
      }
    }
    return null;
  });

  useEffect(() => {
    installFetchAuthInterceptor();

    const onSessionExpired = () => {
      setUser(null);
    };

    const checkTokenExpiry = () => {
      const token = localStorage.getItem('acervo_token');
      if (isTokenExpired(token)) {
        handleExpiredSession();
      }
    };

    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        checkTokenExpiry();
      }
    };

    window.addEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
    window.addEventListener('focus', checkTokenExpiry);
    document.addEventListener('visibilitychange', onVisibilityChange);

    return () => {
      window.removeEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
      window.removeEventListener('focus', checkTokenExpiry);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, []);

  useEffect(() => {
    if (user) {
      saveMockSession(user);
    } else {
      clearMockSession();
    }
  }, [user]);

  const login = async (emailOrUser: string | User): Promise<User> => {
    let authenticatedUser: User;
    if (typeof emailOrUser !== 'string' && emailOrUser && 'kind' in emailOrUser) {
      authenticatedUser = emailOrUser;
    } else {
      const email = typeof emailOrUser === 'string' ? emailOrUser : (emailOrUser as any).email || '';
      const normalizedEmail = email.trim().toLowerCase();
      const isAdmin = normalizedEmail.includes('admin') || normalizedEmail.includes('biblioteca');
      authenticatedUser = {
        id: `usr-${Date.now()}`,
        name: isAdmin ? 'Administrador General' : normalizedEmail.split('@')[0],
        email: normalizedEmail,
        kind: isAdmin ? 'ADMINISTRATIVE' : 'NORMAL',
        role: isAdmin ? 'ADMIN' : undefined,
        category: isAdmin ? undefined : 'STUDENT',
        status: 'ACTIVE',
        createdAt: new Date().toISOString(),
      };
    }

    setUser(authenticatedUser);
    saveMockSession(authenticatedUser);
    return authenticatedUser;
  };

  const updateCurrentUser = (partial: Partial<User>) => {
    setUser((prev) => {
      if (!prev) return null;
      const updated = { ...prev, ...partial };
      saveMockSession(updated);
      try {
        localStorage.setItem('acervo_current_user', JSON.stringify(updated));
      } catch {}
      return updated;
    });
  };

  const logout = () => {
    setUser(null);
    clearMockSession();
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        isAuthenticated: Boolean(user),
        login,
        updateCurrentUser,
        logout,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = (): AuthContextType => {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
};
