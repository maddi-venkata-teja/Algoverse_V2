import React, { useState, useEffect, useRef } from "react";
import { Link, useNavigate } from "react-router-dom";
import Navbar from "@/components/Navbar";
import Footer from "@/components/Footer";
import { motion } from "framer-motion";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { User, Mail, Lock, EyeOff, Eye, AlertCircle } from "lucide-react";
import { useToast } from "@/components/ui/use-toast";
import { API_URL } from "@/lib/config"; // reads VITE_API_URL (your deployed backend)

/*
 * MongoDB is reached only through the backend. Never put the connection string in frontend code.
 * Backend routes used by this page:
 *   POST /api/auth/signup  { name, email, password }  -> { token }
 *   POST /api/auth/login   { email, password }        -> { token }
 *   POST /api/auth/google  { credential }             -> { token }   (backend verifies the Google ID token)
 *   GET  /api/auth/me      (Bearer token)             -> { user: { name, email, isAdmin } }
 *   GET  /api/admin/users  (Bearer token, admin only) -> { users: [{ name, email, provider, createdAt, lastLoginAt }] }
 */
const GOOGLE_CLIENT_ID = import.meta.env.VITE_GOOGLE_CLIENT_ID as string | undefined;

type Account = { name?: string; email?: string; isAdmin?: boolean };
type AdminUser = { name?: string; email?: string; provider?: string; createdAt?: string; lastLoginAt?: string };

const COLUMNS: [keyof AdminUser, string][] = [
  ["name", "Name"],
  ["email", "Email"],
  ["provider", "Method"],
  ["createdAt", "Signed up"],
  ["lastLoginAt", "Last login"],
];

const downloadCsv = (users: AdminUser[]) => {
  const cell = (value?: string) => {
    let text = value ?? "";
    if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`; // stops Excel running user text as a formula
    return `"${text.replace(/"/g, '""')}"`;
  };
  const rows = [COLUMNS.map(([, label]) => label), ...users.map((u) => COLUMNS.map(([key]) => cell(u[key])))];
  const url = URL.createObjectURL(new Blob(["\uFEFF" + rows.map((r) => r.join(",")).join("\r\n")], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "algoverse-users.csv";
  link.click();
  URL.revokeObjectURL(url);
};

const SignUpPage: React.FC = () => {
  // --- State Variables ---
  const [isLogin, setIsLogin] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [generalError, setGeneralError] = useState<string | null>(null);

  const [busy, setBusy] = useState(false);
  const [token, setToken] = useState<string | null>(() => localStorage.getItem("token"));
  const [account, setAccount] = useState<Account | null>(null);
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [adminError, setAdminError] = useState<string | null>(null);

  // --- Hooks ---
  const navigate = useNavigate();
  const { toast } = useToast();

  const googleRef = useRef<HTMLDivElement>(null);

  // --- Google OAuth ---
  const handleGoogle = async ({ credential }: { credential: string }) => {
    setGeneralError(null);
    try {
      const res = await fetch(`${API_URL}/api/auth/google`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ credential }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.token) throw new Error(data.msg || `Google login failed (status ${res.status})`);
      localStorage.setItem("token", data.token);
      toast({ title: "Login Successful!", duration: 4000 });
      navigate("/");
    } catch (e) {
      setGeneralError((e as Error).message);
    }
  };

  useEffect(() => {
    if (!GOOGLE_CLIENT_ID) return;
    const render = () => {
      const google = (window as any).google;
      const box = googleRef.current;
      if (!google || !box) return;
      google.accounts.id.initialize({ client_id: GOOGLE_CLIENT_ID, callback: handleGoogle });
      box.innerHTML = "";
      google.accounts.id.renderButton(box, {
        theme: "filled_black",
        size: "large",
        text: "continue_with",
        width: Math.min(box.offsetWidth, 400),
      });
    };
    if ((window as any).google) {
      render();
      return;
    }
    let script = document.getElementById("google-gsi") as HTMLScriptElement | null;
    if (!script) {
      script = document.createElement("script");
      script.id = "google-gsi";
      script.src = "https://accounts.google.com/gsi/client";
      script.async = true;
      document.head.appendChild(script);
    }
    script.addEventListener("load", render);
    return () => script?.removeEventListener("load", render);
  }, [token]);

  // --- Who is logged in? ---
  useEffect(() => {
    if (!token) return;
    fetch(`${API_URL}/api/auth/me`, { headers: { Authorization: `Bearer ${token}` } })
      .then(async (res) => {
        if (res.status === 401) {
          localStorage.removeItem("token");
          setToken(null);
        } else if (res.ok) {
          const data = await res.json();
          setAccount(data.user ?? data);
        }
      })
      .catch(() => {});
  }, [token]);

  // --- Admin user list ---
  useEffect(() => {
    if (!token || !account?.isAdmin) return;
    fetch(`${API_URL}/api/admin/users`, { headers: { Authorization: `Bearer ${token}` } })
      .then(async (res) => {
        if (!res.ok) throw new Error(`Could not load users (status ${res.status})`);
        const data = await res.json();
        setUsers(Array.isArray(data) ? data : data.users ?? []);
      })
      .catch((e: Error) => setAdminError(e.message));
  }, [token, account?.isAdmin]);

  const handleLogout = () => {
    localStorage.removeItem("token");
    setToken(null);
    setAccount(null);
    setUsers([]);
  };

  // --- Frontend Form Validation Logic ---
  const validateForm = () => {
    const newErrors: Record<string, string> = {};
    setGeneralError(null); // Clear any previous general errors

    if (!email.trim()) {
      newErrors.email = "Email is required";
    } else if (!/\S+@\S+\.\S+/.test(email)) {
      newErrors.email = "Email is invalid";
    }

    if (!password) {
      newErrors.password = "Password is required";
    } else if (password.length < 8 && !isLogin) {
      newErrors.password = "Password must be at least 8 characters";
    }

    if (!isLogin) {
      if (!name.trim()) {
        newErrors.name = "Name is required";
      }
      if (password !== confirmPassword) {
        newErrors.confirmPassword = "Passwords do not match";
      }
    }

    setErrors(newErrors);
    const isValid = Object.keys(newErrors).length === 0;
    return isValid;
  };

  // --- Form Submission Handler ---
  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();

    setErrors({}); // Clear previous field-specific errors
    setGeneralError(null); // Clear previous general errors

    // Step 1: Run frontend validation
    if (!validateForm()) {
      toast({
        title: "Validation Error",
        description: "Please correct the highlighted fields.",
        variant: "destructive",
        duration: 3000,
      });
      return; // IMPORTANT: Stop execution if frontend validation fails
    }

    setBusy(true);

    // Step 2: Prepare API call parameters
    const endpoint = isLogin ? "api/auth/login" : "api/auth/signup";
    const body = isLogin
      ? JSON.stringify({ email, password })
      : JSON.stringify({ name, email, password });

    const backendUrl = `${API_URL}/${endpoint}`;

    // Step 3: Make the API call
    try {
      const response = await fetch(backendUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: body,
      });

      // Step 4: Attempt to parse JSON response
      let data;
      try {
        data = await response.json();
      } catch {
        // If JSON parsing fails, it's likely a non-JSON response from the server (e.g., HTML error page, or empty response).
        setGeneralError("An unexpected server response occurred. Please try again.");
        toast({
          title: "Server Error",
          description: "Received an unreadable response from the server. Please try again later.",
          variant: "destructive",
          duration: 5000,
        });
        return; // IMPORTANT: Stop execution if JSON parsing fails
      }

      // Step 5: Handle API response based on 'response.ok'
      if (response.ok) {
        // --- SUCCESS PATH ---
        if (data.token) {
          localStorage.setItem("token", data.token);
        }

        toast({
          title: isLogin ? "Login Successful!" : "Account created!",
          description: data.msg || `You have successfully ${isLogin ? "logged in." : "signed up."}`,
          duration: 5000,
        });

        setTimeout(() => {
          navigate("/"); // Redirect to a dashboard or home page after auth
        }, 2000);
      } else {
        // --- ERROR PATH (response.ok is FALSE, i.e., status is 4xx or 5xx) ---
        let primaryErrorMessage = `An unexpected error occurred during ${isLogin ? "login" : "signup"}.`;
        const backendFieldErrors: Record<string, string> = {};

        // Check if backend returned an 'errors' array (e.g., from express-validator)
        if (data.errors && Array.isArray(data.errors) && data.errors.length > 0) {
          data.errors.forEach((err: { msg: string; param?: string }) => {
            if (err.param) {
              backendFieldErrors[err.param] = err.msg;
            } else {
              // This handles general errors that might be in the 'errors' array but without a 'param'
              primaryErrorMessage = err.msg;
            }
          });
          setErrors(backendFieldErrors); // Update field-specific errors state

          if (Object.keys(backendFieldErrors).length > 0) {
            toast({
              title: "Validation Failed",
              description: "Please check the highlighted fields.",
              variant: "destructive",
              duration: 5000,
            });
          } else {
            // If there are general errors (without param) in the errors array
            setGeneralError(primaryErrorMessage);
            toast({
              title: `${isLogin ? "Login" : "Signup"} Failed`,
              description: primaryErrorMessage,
              variant: "destructive",
              duration: 5000,
            });
          }
        } else if (data.msg) {
          // Handle general error messages from backend (e.g., "User already exists", "Invalid Credentials")
          primaryErrorMessage = data.msg;
          setGeneralError(primaryErrorMessage); // Set as general error
          toast({
            title: `${isLogin ? "Login" : "Signup"} Failed`,
            description: primaryErrorMessage,
            variant: "destructive",
            duration: 5000,
          });

          // Optional: Map common backend messages to specific field errors for better UX
          if (primaryErrorMessage.toLowerCase().includes("user already exists")) {
            setErrors((prev) => ({ ...prev, email: "This email is already registered." }));
          } else if (primaryErrorMessage.toLowerCase().includes("invalid credentials")) {
            setErrors((prev) => ({ ...prev, email: "Invalid email or password." }));
          }
        } else {
          // Fallback for an unexpected backend error response format (non-ok status, but no 'errors' or 'msg')
          setGeneralError(`Server responded with status ${response.status} but no specific error message.`);
          toast({
            title: `${isLogin ? "Login" : "Signup"} Failed`,
            description: `Server responded with status ${response.status} but no specific error message.`,
            variant: "destructive",
            duration: 5000,
          });
        }
      }
    } catch (error) {
      // This catch block primarily fires for network errors (e.g., backend not running,
      // CORS blocked before any response is received from the server, DNS issues, etc.).
      setGeneralError("Could not connect to the server. Please check your network or try again later.");
      toast({
        title: "Network Error",
        description: "Could not connect to the server. Please try again later.",
        variant: "destructive",
        duration: 5000,
      });
    } finally {
      setBusy(false);
    }
  };

  // --- Function to clear states when switching forms ---
  const handleToggleForm = (isLoginForm: boolean) => {
    setIsLogin(isLoginForm);
    // Reset all form fields and errors
    setEmail("");
    setPassword("");
    setName("");
    setConfirmPassword("");
    setErrors({});
    setGeneralError(null);
    setShowPassword(false);
    setShowConfirmPassword(false);
  };

  // --- Signed-in view (account + admin dashboard) ---
  // Not shown while a form submit is finishing, so the normal redirect home still happens.
  const [signedInOnArrival] = useState(() => Boolean(localStorage.getItem("token")));
  if (signedInOnArrival && token) {
    return (
      <div className="min-h-screen flex flex-col font-inter">
        <Navbar />
        <main className="flex-grow pt-24 pb-16 bg-gray-50 dark:bg-gray-900">
          <div className="container mx-auto px-4 space-y-6">
            <Card className="max-w-md mx-auto dark:bg-gray-800 dark:text-gray-50">
              <CardHeader>
                <CardTitle className="text-2xl text-center">You are logged in</CardTitle>
                <CardDescription className="text-center">{account?.name || account?.email}</CardDescription>
              </CardHeader>
              <CardFooter className="flex justify-center gap-3">
                <Button onClick={() => navigate("/")}>Go to Home</Button>
                <Button variant="outline" onClick={handleLogout}>Log out</Button>
              </CardFooter>
            </Card>

            {account?.isAdmin && (
              <Card className="dark:bg-gray-800 dark:text-gray-50">
                <CardHeader className="flex flex-row items-center justify-between">
                  <CardTitle>Admin: {users.length} users</CardTitle>
                  <Button onClick={() => downloadCsv(users)} disabled={!users.length}>Export CSV</Button>
                </CardHeader>
                <CardContent className="overflow-x-auto">
                  {adminError && <p className="text-red-500 text-sm mb-3">{adminError}</p>}
                  <table className="w-full text-sm text-left">
                    <thead>
                      <tr>{COLUMNS.map(([key, label]) => <th key={key} className="p-2">{label}</th>)}</tr>
                    </thead>
                    <tbody>
                      {users.map((u, i) => (
                        <tr key={u.email || i} className="border-t border-border">
                          {COLUMNS.map(([key]) => <td key={key} className="p-2 whitespace-nowrap">{u[key] || "-"}</td>)}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </CardContent>
              </Card>
            )}
          </div>
        </main>
        <Footer />
      </div>
    );
  }

  // --- Render Method ---
  return (
    <div className="min-h-screen flex flex-col font-inter">
      <Navbar />
      <main className="flex-grow pt-24 pb-16 flex items-center justify-center bg-gray-50 dark:bg-gray-900">
        <div className="container mx-auto px-4">
          <motion.div
            className="max-w-md mx-auto"
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.5 }}
          >
            <Card className="border-border/40 shadow-lg dark:bg-gray-800 dark:text-gray-50">
              <CardHeader className="space-y-1">
                <CardTitle className="text-2xl font-bold text-center">
                  {isLogin ? "Welcome Back!" : "Create an Account"}
                </CardTitle>
                <CardDescription className="text-center text-gray-600 dark:text-gray-400">
                  {isLogin
                    ? "Enter your email and password to access your AlgoVerse account"
                    : "Enter your details to create your AlgoVerse account"}
                </CardDescription>
              </CardHeader>
              <CardContent>
                <form onSubmit={handleSubmit} className="space-y-4">
                  {!isLogin && (
                    <div className="space-y-2">
                      <Label htmlFor="name" className="text-gray-700 dark:text-gray-300">Full Name</Label>
                      <div className="relative">
                        <User className="absolute left-3 top-3 h-4 w-4 text-muted-foreground" />
                        <Input
                          id="name"
                          name="name" // ADDED: name attribute
                          placeholder="John Doe"
                          className={`pl-10 rounded-md ${errors.name ? 'border-red-500' : 'border-gray-300 dark:border-gray-600'} dark:bg-gray-700 dark:text-gray-50`}
                          value={name}
                          onChange={(e) => setName(e.target.value)}
                        />
                      </div>
                      {errors.name && (
                        <p className="text-red-500 text-sm flex items-center mt-1">
                          <AlertCircle className="h-3 w-3 mr-1" /> {errors.name}
                        </p>
                      )}
                    </div>
                  )}

                  <div className="space-y-2">
                    <Label htmlFor="email" className="text-gray-700 dark:text-gray-300">Email</Label>
                    <div className="relative">
                      <Mail className="absolute left-3 top-3 h-4 w-4 text-muted-foreground" />
                      <Input
                        id="email"
                        name="email" // ADDED: name attribute
                        type="email"
                        placeholder="john@example.com"
                        className={`pl-10 rounded-md ${errors.email ? 'border-red-500' : 'border-gray-300 dark:border-gray-600'} dark:bg-gray-700 dark:text-gray-50`}
                        value={email}
                        onChange={(e) => setEmail(e.target.value)}
                      />
                    </div>
                    {errors.email && (
                      <p className="text-red-500 text-sm flex items-center mt-1">
                        <AlertCircle className="h-3 w-3 mr-1" /> {errors.email}
                      </p>
                    )}
                  </div>

                  <div className="space-y-2">
                    <Label htmlFor="password" className="text-gray-700 dark:text-gray-300">Password</Label>
                    <div className="relative">
                      <Lock className="absolute left-3 top-3 h-4 w-4 text-muted-foreground" />
                      <Input
                        id="password"
                        name="password" // ADDED: name attribute
                        type={showPassword ? "text" : "password"}
                        placeholder="••••••••"
                        className={`pl-10 rounded-md ${errors.password ? 'border-red-500' : 'border-gray-300 dark:border-gray-600'} dark:bg-gray-700 dark:text-gray-50`}
                        value={password}
                        onChange={(e) => setPassword(e.target.value)}
                      />
                      <button
                        type="button"
                        className="absolute right-3 top-3 text-muted-foreground hover:text-gray-900 dark:hover:text-gray-100"
                        onClick={() => setShowPassword(!showPassword)}
                      >
                        {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                      </button>
                    </div>
                    {errors.password && (
                      <p className="text-red-500 text-sm flex items-center mt-1">
                        <AlertCircle className="h-3 w-3 mr-1" /> {errors.password}
                      </p>
                    )}
                  </div>

                  {!isLogin && (
                    <div className="space-y-2">
                      <Label htmlFor="confirmPassword" className="text-gray-700 dark:text-gray-300">Confirm Password</Label>
                      <div className="relative">
                        <Lock className="absolute left-3 top-3 h-4 w-4 text-muted-foreground" />
                        <Input
                          id="confirmPassword"
                          name="confirmPassword" // ADDED: name attribute
                          type={showConfirmPassword ? "text" : "password"}
                          placeholder="••••••••"
                          className={`pl-10 rounded-md ${errors.confirmPassword ? 'border-red-500' : 'border-gray-300 dark:border-gray-600'} dark:bg-gray-700 dark:text-gray-50`}
                          value={confirmPassword}
                          onChange={(e) => setConfirmPassword(e.target.value)}
                        />
                        <button
                          type="button"
                          className="absolute right-3 top-3 text-muted-foreground hover:text-gray-900 dark:hover:text-gray-100"
                          onClick={() => setShowConfirmPassword(!showConfirmPassword)}
                        >
                          {showConfirmPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                        </button>
                      </div>
                      {errors.confirmPassword && (
                        <p className="text-red-500 text-sm flex items-center mt-1">
                          <AlertCircle className="h-3 w-3 mr-1" /> {errors.confirmPassword}
                        </p>
                      )}
                    </div>
                  )}

                  {!isLogin && (
                    <div className="flex items-center space-x-2">
                      <input
                        type="checkbox"
                        id="terms"
                        name="terms" // ADDED: name attribute
                        className="h-4 w-4 rounded border-gray-300 text-primary focus:ring-primary dark:bg-gray-700 dark:border-gray-600"
                        required
                      />
                      <Label htmlFor="terms" className="text-sm text-gray-700 dark:text-gray-300">
                        I agree to the{" "}
                        <Link to="/terms" className="text-primary hover:underline">
                          Terms of Service
                        </Link>{" "}
                        and{" "}
                        <Link to="/privacy" className="text-primary hover:underline">
                          Privacy Policy
                        </Link>
                      </Label>
                    </div>
                  )}

                  {generalError && (
                    <p className="text-red-500 text-sm text-center flex items-center justify-center mt-1">
                      <AlertCircle className="h-4 w-4 mr-2" /> {generalError}
                    </p>
                  )}

                  <Button type="submit" disabled={busy} className="w-full bg-primary hover:bg-primary/90 text-white font-semibold py-2 px-4 rounded-md transition-colors duration-200">
                    {busy ? "Please wait..." : isLogin ? "Login to Account" : "Create Account"}
                  </Button>
                </form>

                <div className="relative my-6">
                  <div className="absolute inset-0 flex items-center">
                    <div className="w-full border-t border-border dark:border-gray-700"></div>
                  </div>
                  <div className="relative flex justify-center text-xs uppercase">
                    <span className="bg-card px-2 text-muted-foreground dark:bg-gray-800 dark:text-gray-400">Or continue with</span>
                  </div>
                </div>

                {GOOGLE_CLIENT_ID ? (
                  <div ref={googleRef} className="flex justify-center min-h-[44px]" />
                ) : (
                  <p className="text-center text-sm text-amber-500">Google login needs VITE_GOOGLE_CLIENT_ID.</p>
                )}
                <p className="mt-4 text-center text-sm">
                  <Link to="/" className="text-muted-foreground hover:text-primary hover:underline">
                    Continue without an account
                  </Link>
                </p>
              </CardContent>
              <CardFooter className="flex justify-center">
                <p className="text-sm text-muted-foreground dark:text-gray-400">
                  {isLogin ? "Don't have an account?" : "Already have an account?"}{" "}
                  <Link
                    to="#"
                    onClick={(e) => {
                      e.preventDefault();
                      handleToggleForm(!isLogin);
                    }}
                    className="text-primary hover:underline"
                  >
                    {isLogin ? "Sign up" : "Log in"}
                  </Link>
                </p>
              </CardFooter>
            </Card>
          </motion.div>
        </div>
      </main>
      <Footer />
    </div>
  );
};

export default SignUpPage;
