import type { ReactNode } from 'react'
import { Dialog, IconButton, Box } from '@mui/material'
import CloseIcon from '@mui/icons-material/Close'
import { tokens, fs } from '../theme'
import { useLayoutMode } from '../hooks/useLayoutMode'
import BottomSheet from './mobile/BottomSheet'

interface ItemCardOverlayProps {
  open: boolean
  onClose: () => void
  title: string
  mobileTitle: string
  ariaLabel: string
  desktop: ReactNode
  mobile: ReactNode
}

export default function ItemCardOverlay({
  open, onClose, title, mobileTitle, ariaLabel, desktop, mobile,
}: ItemCardOverlayProps) {
  const { mode } = useLayoutMode()
  if (mode === 'mobile') {
    return (
      <BottomSheet open={open} onClose={onClose} title={mobileTitle}>
        {mobile}
      </BottomSheet>
    )
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      maxWidth="lg"
      fullWidth
      scroll="body"
      aria-label={ariaLabel}
      PaperProps={{
        sx: {
          bgcolor: tokens.bg1,
          border: `1px solid ${tokens.borderHi}`,
          borderTop: `2px solid ${tokens.gold}`,
          borderRadius: `${tokens.radiusLg}px`,
          backgroundImage: 'none',
        },
      }}
    >
      <Box sx={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        p: '10px 14px', borderBottom: `1px solid ${tokens.border}`,
      }}>
        <Box sx={{
          fontFamily: tokens.fontHead, fontWeight: 700, fontSize: fs.f14,
          letterSpacing: '.1em', textTransform: 'uppercase', color: tokens.text0,
        }}>
          {title}
        </Box>
        <IconButton
          size="small" onClick={onClose} aria-label="Закрыть карточку"
          sx={{ color: tokens.text2, '&:hover': { color: tokens.text0, bgcolor: 'transparent' } }}
        >
          <CloseIcon sx={{ fontSize: 18 }} />
        </IconButton>
      </Box>

      <Box sx={{ p: '14px' }}>
        {desktop}
      </Box>
    </Dialog>
  )
}
