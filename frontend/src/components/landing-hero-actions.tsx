"use client"

import * as React from "react"

import { buttonVariants } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { hasAuthTokens } from "@/lib/auth"

function subscribe(callback: () => void) {
  window.addEventListener("storage", callback)
  window.addEventListener("pageshow", callback)
  return () => {
    window.removeEventListener("storage", callback)
    window.removeEventListener("pageshow", callback)
  }
}

export function LandingHeroActions() {
  const isAuth = React.useSyncExternalStore(
    subscribe,
    hasAuthTokens,
    () => false
  )

  return (
    <div className="flex flex-wrap items-center justify-center gap-2">
      <a
        href={isAuth ? "/dashboard" : "/signup"}
        className={cn(
          buttonVariants({ size: "lg" }),
          "public-primary-capsule"
        )}
      >
        {isAuth ? "Open dashboard" : "Get Started"}
      </a>
      <a
        href="/docs"
        className={cn(
          buttonVariants({ variant: "link", size: "lg" }),
          "rounded-full border border-white/55 bg-[#1257a5]/80 px-4 text-white hover:bg-[#144f9a] hover:no-underline focus-visible:ring-white"
        )}
      >
        Explore Documentation
      </a>
    </div>
  )
}
