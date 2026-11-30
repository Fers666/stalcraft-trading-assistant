/**
 * Карточка артефакта из «Ленты» — read-only обозреватель варианта
 * «предмет × качество × заточка».
 *
 * Содержимое переиспользует карточку «Избранного» (LotStatCard / мобильный
 * MobileLotStatCard): оба уже развязаны от watchlist-записи и принимают
 * itemId/region/qualityFilter/enchantFilter. Предмет из ленты у пользователя
 * не отслеживается, поэтому «выгодные лоты» питаются из /feed/lots
 * (signalsSource='feed') — watchlist-сигналы для него всегда пусты.
 *
 * Модалка допущена дизайн-контрактом по исключению для read-only
 * карточки-обозревателя (design/v5/DIRECTION.md §4): ничего не меняет,
 * то же содержимое доступно на странице предмета, закрывается по ESC и
 * клику вне, возвращает фокус на строку-источник.
 */
import type { FeedLot } from '../api/feed'
import LotStatCard from './LotStatCard'
import MobileLotStatCard from './mobile/MobileLotStatCard'
import ItemCardOverlay from './ItemCardOverlay'

export interface ArtifactModalProps {
  open: boolean
  lot: FeedLot
  onClose: () => void
  onViewLots?: () => void
}

export default function ArtifactModal({ open, lot, onClose, onViewLots }: ArtifactModalProps) {
  const itemName = lot.name_ru ?? lot.name_en ?? lot.item_id

  const shared = {
    itemId: lot.item_id,
    region: lot.region,
    qualityFilter: lot.qlt,
    enchantFilter: lot.ptn,
    itemName,
    // Сырой путь: iconUrl применяют сами карточки, повторное применение сломало бы URL.
    iconPath: lot.icon_path,
  }

  const kicker = 'Лента · ' + lot.region

  return (
    <ItemCardOverlay
      open={open}
      onClose={onClose}
      title="Карточка артефакта"
      mobileTitle={itemName}
      ariaLabel={'Карточка артефакта ' + itemName}
      desktop={<LotStatCard {...shared} fullWidth signalsSource="feed" kicker={kicker} onViewLots={onViewLots} />}
      mobile={<MobileLotStatCard {...shared} signalsSource="feed" kicker={kicker} />}
    />
  )
}
