"use client"

import { createContext, useState, useEffect, ReactNode } from "react"
import {
  getAuthStatus,
  login as apiLogin,
  logout as apiLogout,
  setUnauthorizedHandler,
  verifyAuth,
  verifyPasskeyLogin,
} from "@/lib/api"
import { useRouter } from "next/navigation"

interface AuthContextType {
  isAuthenticated: boolean
  isAuthEnabled: boolean
  passkeysEnabled: boolean
  setPasskeysEnabled: (enabled: boolean) => void
  login: (username: string, password: string, rememberMe?: boolean) => Promise<void>
  loginWithPasskey: (
    challengeId: string,
    credential: Record<string, unknown>,
    rememberMe?: boolean
  ) => Promise<void>
  logout: () => Promise<void>
  isLoading: boolean
}

export const AuthContext = createContext<AuthContextType | undefined>(undefined)

export const AuthProvider = ({ children }: { children: ReactNode }) => {
  const [isAuthenticated, setIsAuthenticated] = useState(false)
  const [isAuthEnabled, setIsAuthEnabled] = useState(false)
  const [passkeysEnabled, setPasskeysEnabled] = useState(false)
  const [isLoading, setIsLoading] = useState(true)
  const router = useRouter()

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setIsAuthenticated(false)
      router.push("/login")
    })
    return () => {
      setUnauthorizedHandler(null)
    }
  }, [router])

  useEffect(() => {
    const checkAuth = async () => {
      try {
        const status = await getAuthStatus()
        setIsAuthEnabled(status.auth_enabled)
        setPasskeysEnabled(Boolean(status.passkeys_enabled))
        if (typeof status.authenticated === "boolean") {
          setIsAuthenticated(status.authenticated)
        } else {
          const isValid = !status.auth_enabled ? true : await verifyAuth()
          setIsAuthenticated(isValid)
        }
      } catch (error) {
        setIsAuthenticated(false)
        console.error("Authentication check failed", error)
      } finally {
        setIsLoading(false)
      }
    }
    checkAuth()
  }, [])

  const login = async (username: string, password: string, rememberMe?: boolean) => {
    try {
      if (rememberMe !== undefined) {
        await apiLogin(username, password, rememberMe)
      } else {
        await apiLogin(username, password)
      }
      setIsAuthenticated(true)
      router.push("/")
    } catch (error) {
      console.error("Login failed", error)
      throw error
    }
  }

  const loginWithPasskey = async (
    challengeId: string,
    credential: Record<string, unknown>,
    rememberMe: boolean = false
  ) => {
    try {
      await verifyPasskeyLogin(challengeId, credential, rememberMe)
      setIsAuthenticated(true)
      router.push("/")
    } catch (error) {
      console.error("Passkey login failed", error)
      throw error
    }
  }

  const logout = async () => {
    try {
      await apiLogout()
    } catch (error) {
      console.error("Logout API call failed", error)
    } finally {
      setIsAuthenticated(false)
      router.push("/login")
    }
  }

  return (
    <AuthContext.Provider
      value={{
        isAuthenticated,
        isAuthEnabled,
        passkeysEnabled,
        setPasskeysEnabled,
        login,
        loginWithPasskey,
        logout,
        isLoading,
      }}
    >
      {children}
    </AuthContext.Provider>
  )
}
