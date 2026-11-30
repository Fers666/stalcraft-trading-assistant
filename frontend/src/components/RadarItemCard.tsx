import LotStatCard from './LotStatCard'
import MobileLotStatCard from './mobile/MobileLotStatCard'
import ItemCardOverlay from './ItemCardOverlay'

export interface RadarCardItem {
  item_id: string
  name_ru: string | null
  name_en: string | null
  icon_path: string | null
  quality_filter: number | null
  enchant_filter: number | null
}

interface RadarItemCardProps {
  item: RadarCardItem
  onClose: () => void
}

const REGION = 'RU'

export default function RadarItemCard({ item, onClose }: RadarItemCardProps) {
  const itemName = item.name_ru ?? item.name_en ?? item.item_id
  const title = itemName + ' · Регион: ' + REGION
  const cardProps = {
    itemId: item.item_id,
    region: REGION,
    itemName,
    iconPath: item.icon_path,
    qualityFilter: item.quality_filter,
    enchantFilter: item.enchant_filter,
    signalsSource: 'radar' as const,
    kicker: 'Радар рынка · ' + REGION,
  }

  return (
    <ItemCardOverlay
      open
      onClose={onClose}
      title={title}
      mobileTitle={title}
      ariaLabel={'Карточка предмета ' + title}
      desktop={<LotStatCard {...cardProps} fullWidth />}
      mobile={<MobileLotStatCard {...cardProps} />}
    />
  )
}
