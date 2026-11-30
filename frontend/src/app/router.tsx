import React, { Suspense, lazy } from 'react';
import { createBrowserRouter, Navigate } from 'react-router-dom';
import { useAuth } from '../features/auth/AuthContext';
import { AdminLayout } from '../components/layout/AdminLayout';
import { UserLayout } from '../components/layout/UserLayout';
import { LoadingSpinner } from '../components/ui/LoadingSpinner';

const lazyNamed = <T extends Record<string, any>, K extends keyof T>(
  loader: () => Promise<T>,
  exportName: K
) => lazy(() => loader().then((module) => ({ default: module[exportName] as React.ComponentType<any> })));

const PageLoader: React.FC = () => (
  <div style={{ padding: '3rem 1rem', display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: '40vh' }}>
    <LoadingSpinner center size="lg" text="Cargando módulo..." />
  </div>
);

const withSuspense = (node: React.ReactNode) => (
  <Suspense fallback={<PageLoader />}>{node}</Suspense>
);

// Auth pages
const LoginPage = lazyNamed(() => import('../pages/auth/LoginPage'), 'LoginPage');
const ForgotPasswordPage = lazyNamed(() => import('../pages/auth/ForgotPasswordPage'), 'ForgotPasswordPage');

// Admin pages
const AdminDashboardPage = lazyNamed(() => import('../pages/admin/AdminDashboardPage'), 'AdminDashboardPage');
const AdminCatalogPage = lazyNamed(() => import('../pages/admin/AdminCatalogPage'), 'AdminCatalogPage');
const AdminNewBookPage = lazyNamed(() => import('../pages/admin/AdminNewBookPage'), 'AdminNewBookPage');
const BookSuccessPage = lazyNamed(() => import('../pages/admin/BookSuccessPage'), 'BookSuccessPage');
const AdminCategoriesPage = lazyNamed(() => import('../pages/admin/AdminCategoriesPage'), 'AdminCategoriesPage');
const AdminUsersPage = lazyNamed(() => import('../pages/admin/AdminUsersPage'), 'AdminUsersPage');
const AdminRequestsPage = lazyNamed(() => import('../pages/admin/AdminRequestsPage'), 'AdminRequestsPage');
const AdminLoansPage = lazyNamed(() => import('../pages/admin/AdminLoansPage'), 'AdminLoansPage');
const AdminNewLoanPage = lazyNamed(() => import('../pages/admin/AdminNewLoanPage'), 'AdminNewLoanPage');
const LoanSuccessPage = lazyNamed(() => import('../pages/admin/LoanSuccessPage'), 'LoanSuccessPage');
const AdminReturnsPage = lazyNamed(() => import('../pages/admin/AdminReturnsPage'), 'AdminReturnsPage');
const AdminReturnConfirmationPlaceholderPage = lazyNamed(
  () => import('../pages/admin/AdminReturnConfirmationPlaceholderPage'),
  'AdminReturnConfirmationPlaceholderPage'
);
const ReturnSuccessPage = lazyNamed(() => import('../pages/admin/ReturnSuccessPage'), 'ReturnSuccessPage');
const AdminSmartSearchPage = lazyNamed(() => import('../pages/admin/AdminSmartSearchPage'), 'AdminSmartSearchPage');
const AdminReportsPage = lazyNamed(() => import('../pages/admin/AdminReportsPage'), 'AdminReportsPage');
const AdminProfilePage = lazyNamed(() => import('../pages/admin/AdminProfilePage'), 'AdminProfilePage');
const AdminActivityHistoryPage = lazyNamed(() => import('../pages/admin/AdminActivityHistoryPage'), 'AdminActivityHistoryPage');
const SearchPage = lazyNamed(() => import('../pages/search/SearchPage'), 'SearchPage');

// User pages
const UserHomePage = lazyNamed(() => import('../pages/user/UserHomePage'), 'UserHomePage');
const UserCatalogPage = lazyNamed(() => import('../pages/user/UserCatalogPage'), 'UserCatalogPage');
const UserBookDetailPage = lazyNamed(() => import('../pages/user/UserBookDetailPage'), 'UserBookDetailPage');
const UserBorrowRequestPage = lazyNamed(() => import('../pages/user/UserBorrowRequestPage'), 'UserBorrowRequestPage');
const UserRequestSuccessPage = lazyNamed(() => import('../pages/user/UserRequestSuccessPage'), 'UserRequestSuccessPage');
const UserRequestsPage = lazyNamed(() => import('../pages/user/UserRequestsPage'), 'UserRequestsPage');
const UserRequestDetailPage = lazyNamed(() => import('../pages/user/UserRequestDetailPage'), 'UserRequestDetailPage');
const UserLoansPage = lazyNamed(() => import('../pages/user/UserLoansPage'), 'UserLoansPage');
const UserProfilePage = lazyNamed(() => import('../pages/user/UserProfilePage'), 'UserProfilePage');

// Error page
const NotFoundPage = lazyNamed(() => import('../pages/errors/NotFoundPage'), 'NotFoundPage');

const RootRedirect: React.FC = () => {
  const { user, isAuthenticated } = useAuth();

  if (!isAuthenticated || !user) {
    return <Navigate to="/login" replace />;
  }

  if (user.kind === 'ADMINISTRATIVE') {
    return <Navigate to="/admin/dashboard" replace />;
  }

  return <Navigate to="/user/home" replace />;
};

/** Redirección inteligente para URLs directas de solicitudes según el rol */
const SolicitudesRedirect: React.FC = () => {
  const { user, isAuthenticated } = useAuth();

  if (!isAuthenticated || !user) {
    return <Navigate to="/login" replace />;
  }

  if (user.kind === 'ADMINISTRATIVE') {
    return <Navigate to="/admin/solicitudes" replace />;
  }

  return <Navigate to="/user/requests" replace />;
};

export const router = createBrowserRouter([
  {
    path: '/',
    element: <RootRedirect />,
  },
  {
    path: '/login',
    element: withSuspense(<LoginPage />),
  },
  {
    path: '/forgot-password',
    element: withSuspense(<ForgotPasswordPage />),
  },
  {
    path: '/solicitudes',
    element: <SolicitudesRedirect />,
  },
  {
    path: '/solicitudes-prestamos',
    element: <SolicitudesRedirect />,
  },
  {
    path: '/solicitudes-alumnos',
    element: <SolicitudesRedirect />,
  },
  {
    path: '/requests',
    element: <SolicitudesRedirect />,
  },
  {
    path: '/admin',
    element: <AdminLayout />,
    children: [
      {
        index: true,
        element: <Navigate to="/admin/dashboard" replace />,
      },
      {
        path: 'dashboard',
        element: withSuspense(<AdminDashboardPage />),
      },
      {
        path: 'activity',
        element: withSuspense(<AdminActivityHistoryPage />),
      },
      {
        path: 'historial',
        element: withSuspense(<AdminActivityHistoryPage />),
      },
      {
        path: 'catalog',
        element: withSuspense(<AdminCatalogPage />),
      },
      {
        path: 'catalog/new',
        element: withSuspense(<AdminNewBookPage />),
      },
      {
        path: 'catalog/:bookId/success',
        element: withSuspense(<BookSuccessPage />),
      },
      {
        path: 'catalog/success',
        element: withSuspense(<BookSuccessPage />),
      },
      {
        path: 'categories',
        element: withSuspense(<AdminCategoriesPage />),
      },
      {
        path: 'users',
        element: withSuspense(<AdminUsersPage />),
      },
      {
        path: 'solicitudes',
        element: withSuspense(<AdminRequestsPage />),
      },
      {
        path: 'solicitudes-alumnos',
        element: withSuspense(<AdminRequestsPage />),
      },
      {
        path: 'solicitudes-prestamos',
        element: withSuspense(<AdminRequestsPage />),
      },
      {
        path: 'requests',
        element: withSuspense(<AdminRequestsPage />),
      },
      {
        path: 'loans/solicitudes',
        element: <Navigate to="/admin/solicitudes" replace />,
      },
      {
        path: 'loans/requests',
        element: <Navigate to="/admin/solicitudes" replace />,
      },
      {
        path: 'loans',
        element: withSuspense(<AdminLoansPage />),
      },
      {
        path: 'loans/new',
        element: withSuspense(<AdminNewLoanPage />),
      },
      {
        path: 'loans/:loanId/success',
        element: withSuspense(<LoanSuccessPage />),
      },
      {
        path: 'returns',
        element: withSuspense(<AdminReturnsPage />),
      },
      {
        path: 'returns/:loanId',
        element: withSuspense(<AdminReturnConfirmationPlaceholderPage />),
      },
      {
        path: 'returns/:loanId/success',
        element: withSuspense(<ReturnSuccessPage />),
      },
      {
        path: 'search',
        element: withSuspense(<AdminSmartSearchPage />),
      },
      {
        path: 'reports',
        element: withSuspense(<AdminReportsPage />),
      },
      {
        path: 'profile',
        element: withSuspense(<AdminProfilePage />),
      },
    ],
  },
  {
    path: '/search',
    element: <AdminLayout />,
    children: [
      {
        index: true,
        element: withSuspense(<SearchPage />),
      },
    ],
  },
  {
    path: '/user',
    element: <UserLayout />,
    children: [
      {
        index: true,
        element: <Navigate to="/user/home" replace />,
      },
      {
        path: 'home',
        element: withSuspense(<UserHomePage />),
      },
      {
        path: 'catalog',
        element: withSuspense(<UserCatalogPage />),
      },
      {
        path: 'catalog/:bookId',
        element: withSuspense(<UserBookDetailPage />),
      },
      {
        path: 'catalog/:bookId/request',
        element: withSuspense(<UserBorrowRequestPage />),
      },
      {
        path: 'catalog/:bookId/solicitar',
        element: withSuspense(<UserBorrowRequestPage />),
      },
      {
        path: 'catalog/:bookId/request/success/:requestId',
        element: withSuspense(<UserRequestSuccessPage />),
      },
      {
        path: 'catalog/:bookId/request/success',
        element: withSuspense(<UserRequestSuccessPage />),
      },
      {
        path: 'requests/:requestId/success',
        element: withSuspense(<UserRequestSuccessPage />),
      },
      {
        path: 'requests',
        element: withSuspense(<UserRequestsPage />),
      },
      {
        path: 'solicitudes',
        element: withSuspense(<UserRequestsPage />),
      },
      {
        path: 'solicitudes-alumnos',
        element: withSuspense(<UserRequestsPage />),
      },
      {
        path: 'solicitudes-prestamos',
        element: withSuspense(<UserRequestsPage />),
      },
      {
        path: 'solicitudes/:requestId',
        element: withSuspense(<UserRequestDetailPage />),
      },
      {
        path: 'requests/:requestId',
        element: withSuspense(<UserRequestDetailPage />),
      },
      {
        path: 'loans',
        element: withSuspense(<UserLoansPage />),
      },
      {
        path: 'profile',
        element: withSuspense(<UserProfilePage />),
      },
    ],
  },
  {
    path: '*',
    element: withSuspense(<NotFoundPage />),
  },
]);
